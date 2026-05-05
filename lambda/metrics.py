"""
RAGAS-style evaluation metrics implemented with Claude as the LLM judge.

Metrics:
  faithfulness      — answer claims are supported by retrieved context
  answer_relevancy  — answer addresses the question
  context_precision — retrieved chunks are relevant to the question
  context_recall    — retrieved chunks cover the reference answer facts

All scores are floats in [0.0, 1.0]. Higher is better.
"""

import json
import os
import re

import boto3

REGION   = os.environ.get("AWS_REGION", "us-east-1")
MODEL_ID = "anthropic.claude-3-5-haiku-20241022-v1:0"

_bedrock = None


def _client():
    global _bedrock
    if _bedrock is None:
        _bedrock = boto3.client("bedrock-runtime", region_name=REGION)
    return _bedrock


def _invoke(prompt: str) -> str:
    body = {
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": 512,
        "temperature": 0,
        "messages": [{"role": "user", "content": prompt}],
    }
    resp = _client().invoke_model(modelId=MODEL_ID, body=json.dumps(body))
    return json.loads(resp["body"].read())["content"][0]["text"].strip()


def _parse_score(text: str) -> float:
    """Extract the first float or integer from a model response."""
    match = re.search(r"\b([01](?:\.\d+)?|\d+(?:\.\d+)?)\b", text)
    if match:
        val = float(match.group(1))
        return round(min(max(val, 0.0), 1.0), 4)
    return 0.0


def faithfulness(question: str, answer: str, contexts: list[str]) -> float:
    """
    Score: fraction of claims in `answer` that are supported by `contexts`.
    A score of 1.0 means no hallucinations.
    """
    ctx_block = "\n".join(f"[{i+1}] {c}" for i, c in enumerate(contexts))
    prompt = f"""You are an impartial evaluator measuring hallucination in a RAG system.

QUESTION: {question}

RETRIEVED CONTEXTS:
{ctx_block}

GENERATED ANSWER: {answer}

Task: Score how faithful the answer is to the retrieved contexts on a scale from 0.0 to 1.0.
- 1.0 = every claim in the answer is directly supported by the contexts
- 0.0 = the answer contains claims with no support in the contexts

Respond with ONLY a number between 0.0 and 1.0. No explanation."""
    return _parse_score(_invoke(prompt))


def answer_relevancy(question: str, answer: str) -> float:
    """
    Score: how directly and completely the answer addresses the question.
    """
    prompt = f"""You are an impartial evaluator measuring answer quality in a Q&A system.

QUESTION: {question}

ANSWER: {answer}

Task: Score how relevant and complete the answer is to the question on a scale from 0.0 to 1.0.
- 1.0 = the answer directly and completely addresses the question
- 0.5 = the answer partially addresses the question or includes unnecessary content
- 0.0 = the answer does not address the question at all

Respond with ONLY a number between 0.0 and 1.0. No explanation."""
    return _parse_score(_invoke(prompt))


def context_precision(question: str, contexts: list[str]) -> float:
    """
    Score: fraction of retrieved contexts that are actually relevant to the question.
    Measures retrieval precision.
    """
    if not contexts:
        return 0.0

    scores = []
    for ctx in contexts:
        prompt = f"""You are evaluating the precision of a retrieval system.

QUESTION: {question}

RETRIEVED CHUNK: {ctx}

Task: Score how relevant this chunk is to answering the question on a scale from 0.0 to 1.0.
- 1.0 = highly relevant, contains information useful for answering the question
- 0.0 = completely irrelevant to the question

Respond with ONLY a number between 0.0 and 1.0. No explanation."""
        scores.append(_parse_score(_invoke(prompt)))

    return round(sum(scores) / len(scores), 4)


def context_recall(answer: str, contexts: list[str], reference_answer: str) -> float:
    """
    Score: how much of the reference answer is covered by the retrieved contexts.
    Measures retrieval recall against ground truth.
    """
    if not reference_answer or not contexts:
        return 0.0

    ctx_block = "\n".join(f"[{i+1}] {c}" for i, c in enumerate(contexts))
    prompt = f"""You are evaluating the recall of a retrieval system.

REFERENCE ANSWER (ground truth): {reference_answer}

RETRIEVED CONTEXTS:
{ctx_block}

Task: Score what fraction of the information in the reference answer is covered by the retrieved contexts, from 0.0 to 1.0.
- 1.0 = all key facts in the reference answer are present in the contexts
- 0.5 = about half the key facts are present
- 0.0 = none of the key facts are present

Respond with ONLY a number between 0.0 and 1.0. No explanation."""
    return _parse_score(_invoke(prompt))


def score_example(
    question: str,
    answer: str,
    contexts: list[str],
    reference_answer: str = "",
) -> dict:
    """Run all 4 metrics on a single question-answer-context triple."""
    return {
        "faithfulness":      faithfulness(question, answer, contexts),
        "answer_relevancy":  answer_relevancy(question, answer),
        "context_precision": context_precision(question, contexts),
        "context_recall":    context_recall(answer, contexts, reference_answer),
    }
