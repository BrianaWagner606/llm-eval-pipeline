output "eval_bucket"          { value = aws_s3_bucket.eval.id }
output "lambda_function_name" { value = aws_lambda_function.eval.function_name }
output "lambda_arn"           { value = aws_lambda_function.eval.arn }
output "sns_topic_arn"        { value = aws_sns_topic.alerts.arn }
output "dashboard_name"       { value = aws_cloudwatch_dashboard.eval.dashboard_name }
output "schedule"             { value = aws_cloudwatch_event_rule.schedule.schedule_expression }
