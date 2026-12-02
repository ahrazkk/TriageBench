"""Build tests/fixtures/replay/: a few real dev cases plus the model calls recorded for them.

CI has no API key and no raw logs, so this fixture is how it replays a real evaluation. For six dev
cases it copies the redacted snapshot (log, diff summary, run history, overview), the case and
label rows, and every recorded model reply that B1 and B2 used, then stores the outcomes from the
original result files as the expected answers. tests/test_replay.py replays both systems from the
fixture and checks every outcome against those files.

Usage (needs the local data/raw/ snapshots and cassettes/ recordings):
    python scripts/make_replay_fixture.py
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from triagebench.agent.llm import CassetteLLM
from triagebench.config import REPO_ROOT, settings
from triagebench.data import CaseStore, load_cases, read_jsonl
from triagebench.evals.run import make_system
from triagebench.tools.impl import Toolbox

OUT = REPO_ROOT / "tests" / "fixtures" / "replay"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# Six dev cases from six repos (MIT or Apache-2.0), small logs, a mix of causes, and a mix of
# outcomes: both systems right, only the agent right, and both wrong.
CASE_IDS = [
    "apache/kafka/jobs/127754729796",  # ci_infra_or_config / ci_config
    "eslint/eslint/jobs/127421663888",  # test_assertion / regression
    "gin-gonic/gin/jobs/128333494725",  # lint_failure / environment (B1 wrong, B2 right)
    "prometheus/prometheus/jobs/128520253423",  # lint_failure / ci_config (both wrong)
    "python/mypy/jobs/128333060491",  # lint_failure / regression
    "vitejs/vite/jobs/128437640991",  # test_assertion / flaky
]

# The canonical runs (prompt v2, repeat 0, after the PR-diff fix) the fixture reproduces.
RUNS = {
    "b1": "results/20261108-041559-b1-dev-fix-r0.json",
    "b2": "results/20261108-041617-b2-dev-fix-r0.json",
}

# Fields that must replay exactly. Latency is wall-clock time, so it's left out.
KEEP = [
    "result",
    "errors",
    "steps",
    "tool_calls",
    "repaired",
    "evidence_total",
    "evidence_valid",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "cost_usd",
]


class KeyRecorder(CassetteLLM):
    """Replays from the real recordings and remembers which recording files were read."""

    def __init__(self, cassette_dir: Path) -> None:
        super().__init__(None, cassette_dir, replay_only=True)
        self.used: set[Path] = set()

    def _path(self, key: str) -> Path:
        path = super()._path(key)
        self.used.add(path)
        return path


def pick(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    by = {r[key]: r for r in rows}
    missing = [c for c in CASE_IDS if c not in by]
    if missing:
        raise SystemExit(f"not found: {missing}")
    return [by[c] for c in CASE_IDS]


def main() -> None:
    s = settings()
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "raw").mkdir(parents=True)

    case_rows = pick(read_jsonl(s.cases_file), "id")
    label_rows = pick(read_jsonl(s.labels_file), "case_id")
    write = lambda name, rows: (OUT / name).write_text(  # noqa: E731
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )
    write("cases.jsonl", case_rows)
    write("labels.jsonl", label_rows)

    cases = [c for c in load_cases() if c.id in CASE_IDS]
    for c in cases:
        src, dst = s.data_dir / str(c.job_id), OUT / "raw" / str(c.job_id)
        dst.mkdir()
        for f in sorted(src.iterdir()):
            if f.name.endswith(".leaky.json"):
                continue  # the pre-fix diff is kept locally as evidence; it isn't an input
            if f.suffix == ".json":
                # Logs were redacted at collection; side files can still hold commit sign-offs.
                text = EMAIL.sub("[REDACTED_EMAIL]", f.read_text(encoding="utf-8"))
                (dst / f.name).write_text(text, encoding="utf-8")
            else:
                shutil.copy2(f, dst / f.name)

    # Replay from the fixture's own snapshots, so a scrubbed input that reached a recorded
    # request shows up here as a cassette miss instead of later in CI.
    store = CaseStore(cases, OUT / "raw")
    expected: dict[str, Any] = {}
    used: set[Path] = set()
    for system, path in RUNS.items():
        record = json.loads((REPO_ROOT / path).read_text(encoding="utf-8"))
        recorded = {o["case_id"]: o for o in record["outcomes"]}
        llm = KeyRecorder(s.cassette_dir)
        run = make_system(system, Toolbox(store, allow_live=False), llm=llm)
        outs: dict[str, Any] = {}
        for c in sorted(cases, key=lambda c: c.id):
            got = run(c).model_dump(mode="json")
            want = {k: recorded[c.id][k] for k in KEEP}
            if {k: got[k] for k in KEEP} != want:
                raise SystemExit(f"{system} {c.id}: replay differs from {path}")
            outs[c.id] = want
        used |= llm.used
        expected[system] = {
            "source": path,
            "run_id": record["run_id"],
            "model": record["model"],
            "effort": record["effort"],
            "prompt_version": record["prompt_version"],
            "outcomes": outs,
        }

    for p in sorted(used):
        dst = OUT / "cassettes" / p.parent.name / p.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
    (OUT / "expected.json").write_text(
        json.dumps(expected, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    size = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    print(f"wrote {OUT.relative_to(REPO_ROOT)}: {len(cases)} cases, {len(used)} recordings, "
          f"{size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
