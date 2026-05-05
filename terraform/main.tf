locals {
  account_id = data.aws_caller_identity.current.account_id
  prefix     = "${var.project_name}-${var.environment}"
}

# ── S3 — eval results + dataset ──────────────────────────────────────────────

resource "aws_s3_bucket" "eval" {
  bucket        = "${local.prefix}-${local.account_id}"
  force_destroy = true
  tags          = { Project = var.project_name; Environment = var.environment }
}
resource "aws_s3_bucket_versioning" "eval" {
  bucket = aws_s3_bucket.eval.id
  versioning_configuration { status = "Enabled" }
}
resource "aws_s3_bucket_public_access_block" "eval" {
  bucket                  = aws_s3_bucket.eval.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Lifecycle: keep eval reports for 90 days
resource "aws_s3_bucket_lifecycle_configuration" "eval" {
  bucket = aws_s3_bucket.eval.id
  rule {
    id     = "expire-old-evals"
    status = "Enabled"
    filter { prefix = "evals/" }
    expiration { days = 90 }
  }
}

# Upload eval dataset
resource "aws_s3_object" "dataset" {
  bucket       = aws_s3_bucket.eval.id
  key          = "datasets/rag_eval_dataset.json"
  source       = "${path.root}/../eval_datasets/rag_eval_dataset.json"
  etag         = filemd5("${path.root}/../eval_datasets/rag_eval_dataset.json")
  content_type = "application/json"
}

# ── SNS ───────────────────────────────────────────────────────────────────────

resource "aws_sns_topic" "alerts" {
  name = "${local.prefix}-alerts"
}
resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# ── IAM — Lambda execution role ───────────────────────────────────────────────

resource "aws_iam_role" "lambda" {
  name = "${local.prefix}-lambda-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}
resource "aws_iam_role_policy" "lambda_policy" {
  name = "eval-lambda-policy"
  role = aws_iam_role.lambda.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup","logs:CreateLogStream","logs:PutLogEvents"]
        Resource = "arn:aws:logs:${var.aws_region}:${local.account_id}:*"
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject","s3:PutObject","s3:ListBucket"]
        Resource = [aws_s3_bucket.eval.arn, "${aws_s3_bucket.eval.arn}/*"]
      },
      {
        Effect   = "Allow"
        Action   = "bedrock:InvokeModel"
        Resource = "arn:aws:bedrock:${var.aws_region}::foundation-model/anthropic.claude-3-5-haiku-20241022-v1:0"
      },
      {
        Effect   = "Allow"
        Action   = "sns:Publish"
        Resource = aws_sns_topic.alerts.arn
      },
      {
        Effect   = "Allow"
        Action   = "cloudwatch:PutMetricData"
        Resource = "*"
      }
    ]
  })
}

# ── Lambda — package + deploy ─────────────────────────────────────────────────

data "archive_file" "lambda_zip" {
  type        = "zip"
  source_dir  = "${path.root}/../lambda"
  output_path = "${path.root}/lambda_package.zip"
}

resource "aws_lambda_function" "eval" {
  function_name    = local.prefix
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.12"
  handler          = "handler.handler"
  filename         = data.archive_file.lambda_zip.output_path
  source_code_hash = data.archive_file.lambda_zip.output_base64sha256
  timeout          = 600   # 10 minutes — eval of 10 questions takes ~3-5 min
  memory_size      = 512

  environment {
    variables = {
      EVAL_BUCKET        = aws_s3_bucket.eval.id
      RAG_ENDPOINT_URL   = var.rag_endpoint_url
      SNS_TOPIC_ARN      = aws_sns_topic.alerts.arn
      CW_NAMESPACE       = "LLMEvalPipeline"
      SCORE_THRESHOLD    = var.score_threshold
      AWS_REGION_NAME    = var.aws_region
    }
  }

  depends_on = [aws_iam_role_policy.lambda_policy]
}

resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/${local.prefix}"
  retention_in_days = 30
}

# ── EventBridge — hourly schedule ─────────────────────────────────────────────

resource "aws_cloudwatch_event_rule" "schedule" {
  name                = "${local.prefix}-schedule"
  description         = "Trigger RAG eval pipeline on schedule"
  schedule_expression = var.eval_schedule
}
resource "aws_cloudwatch_event_target" "lambda" {
  rule      = aws_cloudwatch_event_rule.schedule.name
  target_id = "EvalLambda"
  arn       = aws_lambda_function.eval.arn
}
resource "aws_lambda_permission" "eventbridge" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.eval.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.schedule.arn
}

# ── CloudWatch Alarms ─────────────────────────────────────────────────────────

locals {
  metrics_to_alarm = {
    faithfulness      = 0.75
    answer_relevancy  = 0.75
    context_precision = 0.70
    context_recall    = 0.70
  }
}

resource "aws_cloudwatch_metric_alarm" "eval_score" {
  for_each = local.metrics_to_alarm

  alarm_name          = "${local.prefix}-${each.key}-low"
  comparison_operator = "LessThanThreshold"
  evaluation_periods  = 2
  metric_name         = each.key
  namespace           = "LLMEvalPipeline"
  period              = 3600
  statistic           = "Average"
  threshold           = each.value
  alarm_description   = "RAG eval metric ${each.key} dropped below ${each.value}"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  treat_missing_data  = "notBreaching"

  dimensions = { Pipeline = "rag-doc-qa" }
}

# ── CloudWatch Dashboard ──────────────────────────────────────────────────────

resource "aws_cloudwatch_dashboard" "eval" {
  dashboard_name = "${local.prefix}-scores"
  dashboard_body = jsonencode({
    widgets = [
      {
        type = "metric"; x = 0; y = 0; width = 24; height = 8
        properties = {
          title   = "RAG Evaluation Scores Over Time"
          view    = "timeSeries"
          stacked = false
          period  = 3600
          stat    = "Average"
          yAxis   = { left = { min = 0; max = 1 } }
          annotations = {
            horizontal = [{ value = 0.75; label = "Threshold (faithfulness/relevancy)"; color = "#d62728" }]
          }
          metrics = [
            ["LLMEvalPipeline", "faithfulness",      "Pipeline", "rag-doc-qa", { label = "Faithfulness",      color = "#1f77b4" }],
            ["LLMEvalPipeline", "answer_relevancy",  "Pipeline", "rag-doc-qa", { label = "Answer Relevancy",  color = "#2ca02c" }],
            ["LLMEvalPipeline", "context_precision", "Pipeline", "rag-doc-qa", { label = "Context Precision", color = "#ff7f0e" }],
            ["LLMEvalPipeline", "context_recall",    "Pipeline", "rag-doc-qa", { label = "Context Recall",    color = "#9467bd" }],
          ]
        }
      },
      {
        type = "alarm"; x = 0; y = 8; width = 24; height = 4
        properties = {
          title  = "Eval Quality Alarms"
          alarms = [for alarm in aws_cloudwatch_metric_alarm.eval_score : alarm.arn]
        }
      }
    ]
  })
}
