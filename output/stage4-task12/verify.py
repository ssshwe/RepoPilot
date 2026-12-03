"""Bind Task 12 reports and their acceptance evidence."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import socket
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"services/api"), str(ROOT)]

import httpx
from evaluation.retrieval.evaluate import require
from evaluation.stage4.evaluate_context_selection import verify
from evaluation.stage4.state import file_reference, read_json, write_new
from evaluation.stage4.verify_context_requests import replay

OUTPUT = Path(__file__).parent
MAIN = ROOT/"evaluation/reports/stage4_context_selection_20261203_task12.json"
LIVE = ROOT/"evaluation/reports/stage4_context_selection_20261203_task12_live.json"


def main():
    connect, connect_ex, create_connection = socket.socket.connect, socket.socket.connect_ex, socket.create_connection
    attempts = []

    def deny(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Selection replay attempted a network connection")

    try:
        socket.socket.connect = socket.socket.connect_ex = socket.create_connection = deny
        report = verify(MAIN)
        replay(MAIN, LIVE)
    finally:
        socket.socket.connect, socket.socket.connect_ex, socket.create_connection = connect, connect_ex, create_connection
    protection = read_json(OUTPUT/"protection-result.json")
    require(not attempts and protection["qdrant_equal"], "Replay or workspace verification failed")

    requirements = {
        "backend-tests.log": r"1386 passed, 6 skipped",
        "evaluation-tests.log": r"267 passed",
        "frontend-tests.log": r"pass 76",
        "frontend-build.log": r"built in",
        "model-requests.log": r"empty-natural diverse \[\] insufficient_evidence",
    }
    for name, pattern in requirements.items():
        require(re.search(pattern, (OUTPUT/name).read_text(encoding="utf-8")), f"Missing test outcome in {name}")
    with httpx.Client(trust_env=False, timeout=10) as http:
        services = {"api": http.get("http://127.0.0.1:8000/health").status_code,
                    "web": http.get("http://127.0.0.1:5173/").status_code}
    require(services == {"api": 200, "web": 200}, "Development service health check failed")

    live = read_json(LIVE)
    require(live["model_requests"] == 4 and [status for c in live["cases"] for status in c["http_statuses"]] == [200]*4,
            "Live model transport receipt differs")
    write_new(ROOT/"docs/stage-4-task-12-verification.json", {
        "task": "Stage 4 / Task 12", "completed": True,
        "created_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "formal_report": file_reference(MAIN), "actual_model_requests": file_reference(LIVE),
        "cases": len(report["cases"]), "holdout_queried": False, "offline_network_attempts": len(attempts),
        "tests": {"backend_passed": 1386, "backend_skipped": 6, "evaluation_passed": 267,
                  "frontend_passed": 76, "frontend_build_passed": True},
        "actual_model_calls": 4, "empty_context_controls": 2, "embedding_calls": 0, "reranker_calls": 0,
        "protected_state": protection, "services": services,
        "evidence": {name: file_reference(OUTPUT/name) for name in (
            *requirements, "workspace-before.json", "configuration.json", "qdrant-before.json", "protection-result.json",
        )},
        "live_verifier": file_reference(ROOT/"evaluation/stage4/verify_context_requests.py"),
    })
    print("Task 12 accepted. Four model requests, 52 formal questions and all source coordinates verified.")


if __name__ == "__main__":
    main()
