"""Compare selection policies over frozen Hybrid ranks and replay emitted Sources."""

import argparse
from dataclasses import asdict
from functools import lru_cache
import json
from pathlib import Path
import re
from statistics import mean
import sys
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"services/api"), str(ROOT)]

from app.citations import CitationValidator
from app.context import ContextBuilder
from app.context.selector import ContextSelector
from app.rag.prompt import build_rag_messages
from app.retrieval.candidates import to_retrieval_results
from app.retrieval.hybrid import HybridResult
from evaluation.retrieval.evaluate import require, source_file
from evaluation.stage4.dataset import load_dataset
from evaluation.stage4.metrics import covered, evidence_coverage, percentile
from evaluation.stage4.state import file_reference, fingerprint, read_json, write_new

DATASET = ROOT/"evaluation/datasets/stage4_retrieval.json"
HYBRID = ROOT/"evaluation/reports/stage4_hybrid_20261027_task8.json"
STRATEGIES = {name: ContextSelector(mode=name) for name in ("ranked", "diverse")}
IMPLEMENTATION = (
    "services/api/app/context/selector.py", "services/api/app/context/builder.py",
    "services/api/app/citations/validator.py", "services/api/app/rag/prompt.py",
    "services/api/app/indexing/ast_chunker.py", "services/api/app/indexing/chunker.py",
    "evaluation/stage4/evaluate_context_selection.py",
)
POOL_LIMIT = 8
BUDGET = {"max_context_chunks": 5, "max_context_characters": 16000}
BLOCKS = re.compile(r"^\[SOURCE (S[1-9][0-9]*)\]\n(.*?)\n\[/SOURCE \1\]$", re.MULTILINE | re.DOTALL)
BODY = re.compile(r"^\[UNTRUSTED_REPOSITORY_CONTEXT_BEGIN\]\n(.*?)\n\[UNTRUSTED_REPOSITORY_CONTEXT_END\]$", re.MULTILINE | re.DOTALL)


def json_value(value):
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


@lru_cache(maxsize=256)
def original_lines(repository, path):
    source = source_file(ROOT/"workspaces"/repository, path)
    return source.read_bytes().decode("utf-8-sig").splitlines(keepends=True)


def prompt_sources(messages, context):
    """Parse the actual RAG message and verify each escaped block and code slice."""
    if not context.sources:
        require(messages == [], "Empty context must skip generation")
        return []
    require(len(messages) == 3 and messages[1]["role"] == "user", "Unexpected RAG context envelope")
    body = BODY.search(messages[1]["content"])
    require(body is not None and body[1] == context.text, "Wire context differs from builder output")
    blocks = list(BLOCKS.finditer(body[1]))
    require(len(blocks) == len(context.sources) and "\n\n".join(m[0] for m in blocks) == body[1],
            "Wire source inventory differs")
    sources = []
    for block, source in zip(blocks, context.sources, strict=True):
        payload = json.loads(block[2])
        start, end = payload["lines"]["start"], payload["lines"]["end"]
        require((block[1], payload["repository"], payload["path"], start, end, payload["content"]) ==
                (source.source_id, source.repository, source.path, source.start_line, source.end_line, source.content),
                "Wire source metadata or emitted coordinates differ")
        lines = original_lines(source.repository, source.path)
        require(1 <= start <= end <= len(lines) and payload["content"] == "".join(lines[start-1:end]),
                "Source text differs from the original file")
        sources.append({"source_id": block[1], "path": payload["path"], "start_line": start, "end_line": end})
    return sources


def prepare(case, pool, selector, builder):
    started = perf_counter_ns()
    selection = selector.select(case["repository"], pool)
    context = builder.build(case["repository"], selection.results)
    elapsed = (perf_counter_ns() - started) / 1_000_000
    citations = CitationValidator().validate(case["repository"], list(context.source_map),
        context=context, retrieval_results=selection.results)
    messages = [m.model_dump() for m in build_rag_messages(case["query"], context)] if context.sources else []
    sources = prompt_sources(messages, context)
    ranks = [{"chunk_id": selected.chunk_id, "input_position": index, "retrieval_rank": pool[index - 1].rank,
              "builder_rank": selected.rank} for index, selected in zip(selection.input_positions, selection.results, strict=True)]
    report = {"selected": ranks, "context": json_value(asdict(context)),
              "citations": [c.model_dump() for c in citations], "prompt_sha256": fingerprint(messages),
              "coverage": evidence_coverage(sources, case["evidence"]),
              "distinct_source_files": len({s["path"] for s in sources})}
    return selection, context, messages, report, elapsed


def load_inputs():
    original_lines.cache_clear()
    data, _ = load_dataset(DATASET, ROOT/"workspaces")
    cases = [case for case in data["cases"] if case["split"] in ("dev", "regression")]
    frozen = read_json(HYBRID)
    require(len(cases) == 52 and [c["id"] for c in cases] == [row["id"] for row in frozen["cases"]],
            "Task 8 inventory differs from the fixed evaluation cases")
    require({key: frozen["configuration"][key] for key in BUDGET} == BUDGET, "Frozen budget changed")
    return cases, frozen["cases"]


def compare_case(case, original):
    hybrid = HybridResult.from_dict(original["hybrid"])
    require((hybrid.request.repository, hybrid.request.query, hybrid.request.limits.top_k) ==
            (case["repository"], case["query"], 5), "Hybrid question or cutoff differs")
    pool = to_retrieval_results(hybrid.fused.candidates, repository=case["repository"],
        index_revision=hybrid.fused.index_revision, top_k=POOL_LIMIT, score_channel="rrf")
    builder = ContextBuilder(**BUDGET)
    strategies, costs = {}, {}
    for name, selector in STRATEGIES.items():
        _, _, _, strategies[name], costs[name] = prepare(case, pool, selector, builder)
    ranked, diverse = strategies["ranked"], strategies["diverse"]
    require(ranked["context"] == original["strategies"]["hybrid"]["context"],
            "Ranked policy changed the frozen Task 8 context")
    diagnostics = []
    for label in case["evidence"]:
        supports = {name: [{key: source[key] for key in ("source_id", "chunk_id", "start_line", "end_line")}
                           for source in entry["context"]["sources"] if source["path"] == label["path"]
                           and source["start_line"] <= label["end_line"] and source["end_line"] >= label["start_line"]]
                    for name, entry in strategies.items()}
        diagnostics.append({"required": label, "in_window": covered([r.model_dump() for r in pool], label),
                            "ranked_covered": covered(ranked["context"]["sources"], label),
                            "diverse_covered": covered(diverse["context"]["sources"], label),
                            "supporting_sources": supports})
    return {"id": case["id"], "repository": case["repository"], "query": case["query"],
            "split": case["split"], "category": case["category"], "index_revision": hybrid.fused.index_revision,
            "input_pool": [r.model_dump() for r in pool], "strategies": strategies,
            "evidence_diagnostics": diagnostics}, costs


def summarize(rows):
    groups = {"regression": [r for r in rows if r["split"] == "regression"],
              "dev_positive": [r for r in rows if r["split"] == "dev" and r["category"] != "negative"],
              "dev_negative": [r for r in rows if r["category"] == "negative"],
              "multi_file": [r for r in rows if r["category"] == "multi_file"]}
    result = {}
    for group, cases in groups.items():
        result[group] = {"cases": len(cases)}
        for name in STRATEGIES:
            values = [r["strategies"][name] for r in cases]
            positive = [v["coverage"] for v in values if v["coverage"] is not None]
            result[group][name] = {
                "range_recall": mean(v["range_recall"] for v in positive) if positive else None,
                "line_coverage": mean(v["line_coverage"] for v in positive) if positive else None,
                "complete_cases": sum(v["all_evidence"] for v in positive) if positive else None,
                "mean_distinct_files": mean(v["distinct_source_files"] for v in values),
                "empty_contexts": sum(not v["context"]["sources"] for v in values),
            }
    result["changes"] = {
        "ranges_gained": [r["id"] for r in rows if any(d["diverse_covered"] and not d["ranked_covered"] for d in r["evidence_diagnostics"])],
        "ranges_lost": [r["id"] for r in rows if any(d["ranked_covered"] and not d["diverse_covered"] for d in r["evidence_diagnostics"])],
    }
    return result


def definition():
    return {"dataset": file_reference(DATASET), "hybrid": file_reference(HYBRID), "pool_limit": POOL_LIMIT,
            "builder_budget": BUDGET, "strategies": {name: asdict(s) for name, s in STRATEGIES.items()},
            "implementation": [file_reference(ROOT/name) for name in IMPLEMENTATION], "holdout_queried": False,
            "coverage_basis": "Sources parsed from existing RAG prompt after real ContextBuilder; formal suite does not call a model"}


def compute():
    cases, frozen = load_inputs()
    pairs = [compare_case(case, row) for case, row in zip(cases, frozen, strict=True)]
    rows, timings = zip(*pairs, strict=True)
    return {"definition": definition(), "cases": list(rows), "summary": summarize(rows)}, list(timings)


def verify(path):
    reference = read_json(path)
    report, _ = compute()
    timings = reference.pop("selector_and_builder_ms")
    require(timing_summary(timings["per_case"]) == timings, "Timing summary differs from measured samples")
    require(len(timings["per_case"]) == len(report["cases"]) and reference == report,
            "Selection report or its frozen inputs do not replay")
    return report


def timing_summary(timings):
    return {"per_case": timings, **{name: {label: percentile([t[name] for t in timings], p)
            for label, p in (("p50", .5), ("p95", .95))} for name in STRATEGIES}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--verify-only", type=Path)
    args = parser.parse_args()
    if args.output:
        require(not args.output.exists(), "Existing report must not be overwritten")
        report, timings = compute()
        write_new(args.output, report | {"selector_and_builder_ms": timing_summary(timings)})
    else:
        report = verify(args.verify_only)
    print(json.dumps(report["summary"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
