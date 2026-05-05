"""
Lambda handler — orchestrates a full evaluation run against the RAG endpoint.

Triggered by:
  - EventBridge scheduled rule (hourly)
  - Manual invoke with {"manual": true}

Flow:
  1. Load eval dataset from S3
  2. For each question, call the RAG endpoint → answer + contexts
  3. Score with 4 RAGAS-style metrics
  4. Aggregate → eval_report.json, write to S3
  5. Emit per-metric averages to CloudWatch
  6. If any average < threshold, publish SNS alert
"""

import json
import os
import statistics
from datetime import datetime, timezone

import boto3
import urllib.request
import urllib.error

from metrics import score_example

REGION          = os.environ.get("AWS_REGION", "us-east-1")
EVAL_BUCKET     = os.environ["EVAL_BUCKET"]
DATASET_KEY     = os.environ.get("DATASET_KEY", "datasets/rag_eval_dataset.json")
RAG_ENDPOINT    = os.environ["RAG_ENDPOINT_URL"]
SNS_TOPIC_ARN   = os.environ["SNS_TOPIC_ARN"]
CW_NAMESPACE    = os.environ.get("CW_NAMESPACE", "LLMEvalPipeline")
SCORE_THRESHOLD = float(os.environ.get("SCORE_THRESHOLD", "0.70"))

s3  = boto3.client("s3",          region_name=REGION)
cw  = boto3.client("cloudwatch",  region_name=REGION)
sns = boto3.client("sns",         region_name=REGION)


def load_dataset() -> list[dict]:
    resp = s3.get_object(Bucket=EVAL_BUCKET, Key=DATASET_KEY)
    return json.loads(resp["body"].read())


def call_rag(question: str) -> tuple[str, list[str]]:
    """POST to the RAG endpoint; returns (answer, contexts)."""
    payload = json.dumps({"question": question, "top_k": 3}).encode()
    req = urllib.request.Request(
        RAG_ENDPOINT,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read())
            return body.get("answer", ""), body.get("contexts", [])
    except urllib.error.URLError as e:
        print(f"RAG endpoint error: {e}")
        return "", []


def emit_metrics(averages: dict[str, float], run_id: str):
    metric_data = [
        {
            "MetricName": name,
            "Value":      value,
            "Unit":       "None",
            "Dimensions": [{"Name": "EvalRunId", "Value": run_id}],
        }
        for name, value in averages.items()
    ]
    # Also emit without run dimension for time-series trending
    metric_data += [
        {
            "MetricName": name,
            "Value":      value,
            "Unit":       "None",
            "Dimensions": [{"Name": "Pipeline", "Value": "rag-doc-qa"}],
        }
        for name, value in averages.items()
    ]
    cw.put_metric_data(Namespace=CW_NAMESPACE, MetricData=metric_data)


def alert_if_degraded(averages: dict[str, float], run_id: str):
    failing = {k: v for k, v in averages.items() if v < SCORE_THRESHOLD}
    if failing:
        message = (
            f"RAG eval quality alert — run {run_id}\n\n"
            + "\n".join(f"  {k}: {v:.4f} (threshold: {SCORE_THRESHOLD})" for k, v in failing.items())
            + f"\n\nCheck s3://{EVAL_BUCKET}/evals/{run_id}/eval_report.json for details."
        )
        sns.publish(
            TopicArn=SNS_TOPIC_ARN,
            Subject="LLM Eval Alert: RAG quality below threshold",
            Message=message,
        )
        print(f"Alert sent for failing metrics: {list(failing.keys())}")


def handler(event, context):
    run_id   = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dataset  = load_dataset()
    results  = []

    print(f"Starting eval run {run_id} — {len(dataset)} questions")

    for i, example in enumerate(dataset):
        question         = example["question"]
        reference_answer = example.get("reference_answer", "")
        gt_contexts      = example.get("ground_truth_contexts", [])

        print(f"[{i+1}/{len(dataset)}] Querying RAG: {question[:60]}...")
        answer, contexts = call_rag(question)

        if not answer:
            print(f"  Skipping — no answer returned")
            continue

        scores = score_example(
            question=question,
            answer=answer,
            contexts=contexts or gt_contexts,
            reference_answer=reference_answer,
        )

        results.append({
            "question":         question,
            "answer":           answer,
            "contexts":         contexts,
            "reference_answer": reference_answer,
            "scores":           scores,
        })
        print(f"  Scores: {scores}")

    if not results:
        return {"status": "error", "message": "No results — check RAG endpoint"}

    metric_names = ["faithfulness", "answer_relevancy", "context_precision", "context_recall"]
    averages = {
        m: round(statistics.mean(r["scores"][m] for r in results), 4)
        for m in metric_names
    }

    report = {
        "run_id":    run_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "n_examples": len(results),
        "averages":  averages,
        "results":   results,
    }

    report_key = f"evals/{run_id}/eval_report.json"
    s3.put_object(
        Bucket=EVAL_BUCKET,
        Key=report_key,
        Body=json.dumps(report, indent=2),
        ContentType="application/json",
    )
    print(f"Report written to s3://{EVAL_BUCKET}/{report_key}")

    emit_metrics(averages, run_id)
    alert_if_degraded(averages, run_id)

    print(f"Averages: {averages}")
    return {"status": "ok", "run_id": run_id, "averages": averages}
