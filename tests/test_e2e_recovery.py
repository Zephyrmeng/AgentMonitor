"""Each scenario owns its TLS listener, uvicorn process, outbox and durable relay."""
from pathlib import Path
import sys
from threading import current_thread

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import p0_e2e_lab
from scripts.run_p0_e2e import SCENARIOS, offline_waits, run_scenario


def test_websocket_worker_startup_failure_reaches_caller(monkeypatch):
    ws = p0_e2e_lab._SyncAsyncWs("wss://unused.invalid", tls=None, headers={})
    workers = []

    def fail_loop_init(session):
        workers.append(current_thread())
        raise OSError("loop init failed")

    monkeypatch.setattr(p0_e2e_lab.asyncio, "run", fail_loop_init)
    result = ws._ready.result
    monkeypatch.setattr(ws._ready, "result", lambda: result(timeout=2))
    with pytest.raises(OSError, match="loop init failed"):
        with ws:
            pytest.fail("handshake unexpectedly succeeded")
    worker, = workers
    assert not worker.is_alive()


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda scenario: scenario.__name__)
def test_collector_to_phone(scenario):
    details = run_scenario(scenario)
    if scenario is offline_waits:
        assert {case: (row["alerts"], row["pending"]) for case, row in details.items()} == {
            "closed_one_batch": (0, 0), "closed_across_batches": (0, 0),
            "still_open": (1, 1), "mixed": (1, 1),
            "legacy_confirmation_duplicate": (1, 1), "legacy_reply_first": (0, 0),
            "empty_authority": (2, 2),
            "acked_confirmation_duplicate": (1, 1), "acked_reply_first": (0, 0),
        }
