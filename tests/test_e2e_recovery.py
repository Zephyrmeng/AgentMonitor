"""Each scenario owns its TLS listener, uvicorn process, outbox and durable relay."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.run_p0_e2e import SCENARIOS, offline_waits, run_scenario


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
