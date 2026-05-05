# LLM Evaluation Pipeline

Automated quality measurement for RAG and LLM systems. Runs RAGAS-style evaluation metrics (faithfulness, answer relevancy, context precision, context recall) against your RAG endpoint on a scheduled basis, stores results in S3, and surfaces them in a CloudWatch dashboard with alarms when quality drops below threshold.

## Why This Exists

Most teams ship RAG systems and assume they work. This pipeline continuously proves it — or catches regressions before users do.

```
Interview question: "How do you know your RAG system is working?"
Without this: "We tested it manually."
With this:    "We run automated faithfulness + relevancy evals on a schedule,
               track scores in CloudWatch, and get paged when they drop."
```

## Architecture

```
EventBridge (scheduled, hourly)
        │
        ▼
  Lambda — Eval Orchestrator
        │
        ├─ Load eval dataset from S3
        │  (question + ground_truth_context + reference_answer)
        │
        ├─ For each question:
        │    POST /query → RAG endpoint
        │    → answer + retrieved_contexts
        │
        ├─ Score each answer:
        │    faithfulness       = is the answer grounded in retrieved contexts?
        │    answer_relevancy   = does the answer address the question?
        │    context_precision  = are retrieved chunks relevant to the question?
        │    context_recall     = do chunks cover the reference answer?
        │
        ├─ Aggregate scores → eval_report.json
        │
        ├─ Write to S3: evals/<date>/eval_report.json
        │
        ├─ Emit metrics to CloudWatch (custom namespace)
        │
        └─ If any score < threshold → SNS alert
                 │
                 ▼
          CloudWatch Dashboard
          — eval scores over time (all 4 metrics)
          — per-question breakdown
          — score trend (improving / degrading)
```

## Metrics

| Metric | What It Measures | Alert Threshold |
|---|---|---|
| `faithfulness` | Answer only contains claims from retrieved context (hallucination detection) | < 0.75 |
| `answer_relevancy` | Answer actually addresses the question asked | < 0.75 |
| `context_precision` | Retrieved chunks are about the question (retrieval quality) | < 0.70 |
| `context_recall` | Retrieved chunks cover all facts in the reference answer | < 0.70 |

All scores range 0.0–1.0. Higher is better.

## Stack

| Layer | Service |
|---|---|
| Scheduler | Amazon EventBridge |
| Evaluation Logic | AWS Lambda (Python 3.12) |
| LLM Scoring | Amazon Bedrock (Claude 3.5 Haiku) |
| Eval Dataset | Amazon S3 |
| Metrics | Amazon CloudWatch (custom namespace) |
| Alerts | Amazon SNS |
| RAG Target | Any HTTP endpoint (configurable) |
| Infrastructure | Terraform |

## Project Structure

```
llm-eval-pipeline/
├── lambda/
│   ├── handler.py              # Lambda entry point — orchestrates eval run
│   ├── metrics.py              # RAGAS-style metric implementations
│   └── requirements.txt        # boto3, requests
├── eval_datasets/
│   └── rag_eval_dataset.json   # Sample Q&A eval set (10 questions)
├── terraform/
│   ├── providers.tf
│   ├── variables.tf
│   ├── main.tf                 # S3, Lambda, EventBridge, CloudWatch, SNS
│   └── outputs.tf
└── README.md
```

## Deployment

### 1. Provision infrastructure

```bash
cd terraform/
terraform init
terraform apply -var="rag_endpoint_url=http://your-rag-alb-dns/query"
```

### 2. Upload eval dataset

```bash
BUCKET=$(terraform output -raw eval_bucket)
aws s3 cp eval_datasets/rag_eval_dataset.json s3://$BUCKET/datasets/rag_eval_dataset.json
```

### 3. Run an evaluation immediately (skip the schedule)

```bash
FUNCTION=$(terraform output -raw lambda_function_name)
aws lambda invoke \
  --function-name $FUNCTION \
  --payload '{"manual": true}' \
  --cli-binary-format raw-in-base64-out \
  response.json
cat response.json
```

### 4. View results

```bash
# Latest eval report
BUCKET=$(terraform output -raw eval_bucket)
aws s3 cp $(aws s3 ls s3://$BUCKET/evals/ --recursive | sort | tail -1 | awk '{print "s3://'$BUCKET'/"$4}') /tmp/eval_report.json
cat /tmp/eval_report.json

# CloudWatch dashboard
echo "https://console.aws.amazon.com/cloudwatch/home?region=us-east-1#dashboards:name=$(terraform output -raw dashboard_name)"
```

## Eval Dataset Format

```json
[
  {
    "question": "What is the return policy?",
    "ground_truth_contexts": [
      "Items can be returned within 30 days of purchase with a receipt."
    ],
    "reference_answer": "You can return items within 30 days of purchase with a receipt."
  }
]
```

## Architecture Decisions

- **LLM-as-judge for scoring:** Claude evaluates faithfulness and relevancy by checking whether the generated answer is supported by retrieved context and addresses the question. This is the same approach used by RAGAS, TruLens, and DeepEval — no labeled answer dataset required for faithfulness.
- **Scheduled Lambda over always-on service:** Evals run hourly, not per-request. Running per-request would double LLM costs and latency. Scheduled batch evals catch drift within an hour, which is sufficient for production monitoring.
- **Custom CloudWatch namespace:** Storing eval scores as CloudWatch metrics enables free alerting, historical trending, and dashboard widgets — no additional observability infrastructure needed.
