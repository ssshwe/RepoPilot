from copy import deepcopy
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"services/api"), str(ROOT)]

from evaluation.retrieval.evaluate import EvaluationError
from evaluation.stage4.evaluate_context_selection import verify
from evaluation.stage4.state import read_json, write_new
from evaluation.stage4.verify_context_requests import probe_inputs, verify_probe

REPORT = ROOT/"evaluation/reports/stage4_context_selection_20261203_task12.json"
LIVE = ROOT/"evaluation/reports/stage4_context_selection_20261203_task12_live.json"


@pytest.fixture(scope="module")
def probes():
    return list(probe_inputs(REPORT)), read_json(LIVE)


def test_frozen_fifty_two_remain_in_selection_evaluation():
    report = verify(REPORT)
    assert len(report["cases"]) == 52
    assert report["summary"]["regression"]["cases"] == 12
    assert report["summary"]["dev_positive"]["cases"] == 32
    assert report["summary"]["dev_negative"]["cases"] == 8
    assert report["summary"]["changes"]["ranges_lost"] == ["wallet-credit", "ledger-chain"]


def test_stored_actual_model_requests_and_empty_context_gate(probes):
    inputs, live = probes
    for probe, receipt in zip(inputs, live["cases"], strict=True):
        verify_probe(receipt, probe, live["model"])
    assert sum(len(r["requests"]) for r in live["cases"]) == 4
    assert sum(not r["requests"] for r in live["cases"]) == 2


@pytest.mark.parametrize("field", ["messages", "sent_sources", "sent_range_coverage", "http_statuses"])
def test_wire_source_or_model_receipt_tampering_fails(probes, field):
    inputs, live = probes
    receipt = deepcopy(live["cases"][0])
    assert receipt["requests"]
    if field == "messages":
        receipt["requests"][0]["messages"][1]["content"] += "invented"
    else:
        receipt[field] = []
    with pytest.raises(EvaluationError):
        verify_probe(receipt, inputs[0], live["model"])


def test_edited_original_rank_or_order_fails_report_replay(tmp_path):
    edited = read_json(REPORT)
    edited["cases"][0]["strategies"]["diverse"]["selected"][0]["retrieval_rank"] += 1
    output = tmp_path/"edited.json"
    write_new(output, edited)
    with pytest.raises(EvaluationError, match="do not replay"):
        verify(output)
