"""Verify the selected Sources in actual local Code Chat model requests."""

import argparse
import asyncio
import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from openai import AsyncOpenAI

from evaluation.stage4.evaluate_context_selection import (
    BUDGET, STRATEGIES, load_inputs, prepare, prompt_sources, verify,
)
from app.context import ContextBuilder
from app.core.config import get_settings
from app.core.exceptions import RAGResultError
from app.llm.compatible_provider import OpenAICompatibleProvider, _provider_json_schema
from app.rag.prompt import repository_answer_model
from app.rag.service import CodeChatService
from app.schemas.code_chat import CodeChatRequest, CodeChatResponse
from app.schemas.retrieval import RetrievalResult, RetrievalSearchResponse
from evaluation.retrieval.evaluate import require
from evaluation.stage4.metrics import evidence_coverage
from evaluation.stage4.state import file_reference, read_json, write_new

PROBES = ("wallet-credit", "ledger-chain", "empty-natural")


class FrozenRetrieval:
    """Replay the judged candidates through the existing Code Chat service."""

    def __init__(self, selection):
        self.selection = selection

    async def search(self, request):
        return RetrievalSearchResponse(
            repository=request.repository, query=request.query, top_k=request.top_k,
            collection="frozen-task8", embedding_model="qwen3-embedding:0.6b",
            embedding_dimension=1024, retrieval_latency_ms=0, results=list(self.selection.results),
        )


def probe_inputs(report_path):
    report = verify(report_path)
    cases, _ = load_inputs()
    for case, row in zip(cases, report["cases"], strict=True):
        if case["id"] not in PROBES:
            continue
        pool = [RetrievalResult.model_validate(r, strict=True) for r in row["input_pool"]]
        for mode, selector in STRATEGIES.items():
            selection, context, messages, expected, _ = prepare(case, pool, selector, ContextBuilder(**BUDGET))
            yield case, mode, selection, context, messages, expected


def verify_probe(receipt, inputs, model):
    case, mode, _, context, messages, strategy = inputs
    require((receipt["id"], receipt["mode"]) == (case["id"], mode), "Unexpected model probe")
    calls = receipt["requests"]
    require(len(calls) == int(bool(messages)), "Model request count differs from emitted context")
    if calls:
        call, = calls
        require(call["messages"] == messages and call["model"] == model and call["stream"] is False,
                "Actual captured model request differs from frozen prompt")
        schema = repository_answer_model(context)
        require(call["response_format"] == {"type": "json_schema", "json_schema": {
            "name": schema.__name__, "strict": True, "schema": _provider_json_schema(schema.model_json_schema()),
        }} and call["max_tokens"] == 512 and call["temperature"] == 0, "Structured model request differs")
    statuses = receipt["http_statuses"]
    require(len(statuses) <= len(calls) and all(type(status) is int and 100 <= status <= 599 for status in statuses),
            "HTTP status inventory differs from model request count")
    sent = prompt_sources(calls[0]["messages"] if calls else [], context)
    require(receipt["sent_sources"] == sent and receipt["sent_range_coverage"] ==
            evidence_coverage(sent, case["evidence"]) == strategy["coverage"], "Sent source coverage differs")
    response = receipt["result"]
    if response is None:
        require(bool(calls) and receipt["error"] == "controlled_generation_failure",
                "Missing controlled failure or empty-response receipt")
        return
    parsed = CodeChatResponse.model_validate(response, strict=True)
    require(receipt["error"] is None and parsed.repository == case["repository"]
            and parsed.question == case["query"] and parsed.generation.called == bool(calls)
            and parsed.retrieval.used_sources == len(sent) and (not calls or statuses == [200]),
            "Model service receipt scope differs")
    expected_citations = {citation["source_id"]: citation for citation in strategy["citations"]}
    for citation, preview in zip(parsed.citations, parsed.sources, strict=True):
        require(citation.model_dump() == expected_citations[citation.source_id]
                and preview.content == context.source_map[citation.source_id].content,
                "Returned citation or preview differs from the emitted source")


async def capture(report_path, output):
    require(not output.exists(), "Existing model receipt must not be overwritten")
    settings = get_settings()
    require(settings.llm_provider == "openai_compatible" and
            urlsplit(settings.llm_base_url).hostname in {"localhost", "127.0.0.1", "::1"},
            "This proof sends the existing prompt only to the configured local model")
    model = settings.llm_model
    runs = []
    for inputs in probe_inputs(report_path):
        case, mode, selection, context, _, _ = inputs
        requests, statuses = [], []

        async def log_request(request):
            requests.append(json.loads(await request.aread()))

        async def log_status(response):
            statuses.append(response.status_code)

        http = httpx.AsyncClient(trust_env=False, event_hooks={"request": [log_request], "response": [log_status]})
        async with AsyncOpenAI(api_key=settings.llm_api_key.get_secret_value(), base_url=settings.llm_base_url,
                               timeout=settings.llm_timeout_seconds, max_retries=0, http_client=http) as client:
            provider = OpenAICompatibleProvider(api_key=settings.llm_api_key.get_secret_value(),
                base_url=settings.llm_base_url, model=model, timeout_seconds=settings.llm_timeout_seconds, client=client)
            service = CodeChatService(FrozenRetrieval(selection), ContextBuilder(**BUDGET), lambda: provider)
            answer = None
            error = None
            try:
                answer = (await service.answer(CodeChatRequest(
                    repository=case["repository"], question=case["query"], top_k=5))).model_dump()
            except RAGResultError:
                error = "controlled_generation_failure"
        sent = prompt_sources(requests[0]["messages"] if requests else [], context)
        receipt = {"id": case["id"], "mode": mode, "requests": requests, "http_statuses": statuses,
                   "sent_sources": sent, "sent_range_coverage": evidence_coverage(sent, case["evidence"]),
                   "result": answer, "error": error}
        verify_probe(receipt, inputs, model)
        runs.append(receipt)
        print(case["id"], mode, statuses, answer["status"] if answer else error, flush=True)
    write_new(output, {"formal_report": file_reference(report_path), "model": model, "cases": runs,
                       "model_requests": sum(len(r["requests"]) for r in runs), "retry_limit": 0})


def replay(report_path, live_path):
    receipt = read_json(live_path)
    require(receipt["formal_report"] == file_reference(report_path) and receipt["retry_limit"] == 0,
            "Model receipt belongs to a different selection report")
    for inputs, run in zip(probe_inputs(report_path), receipt["cases"], strict=True):
        verify_probe(run, inputs, receipt["model"])
    require(receipt["model_requests"] == sum(len(r["requests"]) for r in receipt["cases"]) == 4,
            "Model call count differs")
    print("Verified four actual requests and two empty-context controls")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--verify-only", type=Path)
    args = parser.parse_args()
    if args.output:
        asyncio.run(capture(args.report, args.output))
    else:
        replay(args.report, args.verify_only)


if __name__ == "__main__":
    main()
