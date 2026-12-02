"""Replay a real recorded evaluation: six dev cases, B1 and B2, every model reply from recordings.

tests/fixtures/replay/ (built by scripts/make_replay_fixture.py) holds redacted snapshots of six
real failed jobs, the model calls recorded when B1 and B2 were evaluated on them, and the outcomes
from those result files. Replaying needs no API key. A change to a prompt, a tool description or
the request format changes the request hash and fails here as a cassette miss; a change to parsing,
evidence verification, cost accounting or scoring fails as a different outcome or metric.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from triagebench.agent.llm import CassetteLLM
from triagebench.data import CaseStore, load_cases, load_labels
from triagebench.evals.metrics import score
from triagebench.evals.run import make_system
from triagebench.tools.impl import Toolbox

FIX = Path(__file__).parent / "fixtures" / "replay"
EXPECTED: dict[str, Any] = json.loads((FIX / "expected.json").read_text(encoding="utf-8"))


def replay(system: str) -> tuple[list[Any], CassetteLLM]:
    cases = sorted(load_cases(FIX / "cases.jsonl"), key=lambda c: c.id)
    box = Toolbox(CaseStore(cases, FIX / "raw"), allow_live=False)
    llm = CassetteLLM(None, FIX / "cassettes", replay_only=True)
    run = make_system(system, box, llm=llm)
    return [run(c) for c in cases], llm


@pytest.mark.parametrize("system", ["b1", "b2"])
def test_replayed_evaluation_matches_the_recorded_run(system: str) -> None:
    want = EXPECTED[system]["outcomes"]
    outcomes, llm = replay(system)

    assert sorted(o.case_id for o in outcomes) == sorted(want)
    assert llm.misses == 0, "a request changed: re-record with a live eval"
    for o in outcomes:
        got = o.model_dump(mode="json")
        assert o.live_calls == 0 and o.replayed_calls == o.steps + int(o.repaired)
        for field, value in want[o.case_id].items():
            if field == "cost_usd":
                assert got[field] == pytest.approx(value, abs=1e-6), (o.case_id, field)
            else:
                assert got[field] == value, (o.case_id, field)


def test_replayed_metrics_match_the_recorded_answers() -> None:
    labels = load_labels(FIX / "labels.jsonl")
    for system in ("b1", "b2"):
        outcomes, _ = replay(system)
        m = score(outcomes, labels)
        recorded = EXPECTED[system]["outcomes"]
        right_a = sum(
            1
            for cid, o in recorded.items()
            if o["result"]["failure_type"] == labels[cid].failure_type
        )
        right_b = sum(
            1
            for cid, o in recorded.items()
            if o["result"]["cause_class"] == labels[cid].cause_class
        )
        assert m["n"] == len(recorded) == 6
        assert m["axis_A"]["accuracy"] == pytest.approx(right_a / 6)
        assert m["axis_B"]["accuracy"] == pytest.approx(right_b / 6)
        assert m["evidence_validity"] == 1.0
