"""Weekly DR review latch. No cluster, no network, no secrets."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DUE = ROOT / "scripts" / "dr_review_due.sh"
RECORD = ROOT / "scripts" / "dr_review_record.sh"
HOOK = ROOT / "scripts" / "dr_review_session_hook.sh"
CHARTER = ROOT / "docs" / "current" / "src" / "operations" / "dr-review.md"


def _run(script: Path, args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        ["bash", str(script), *args],
        cwd=ROOT,
        env=merged,
        text=True,
        capture_output=True,
        check=False,
    )


def test_charter_requires_a_model_generation_reevaluation() -> None:
    text = CHARTER.read_text(encoding="utf-8")
    assert "framework_generation" in text
    assert "model" in text
    assert "A4" in text
    assert "do not start" in text.lower() or "Does not start" in text or "does not start" in text


def test_missing_latch_is_due(tmp_path: Path) -> None:
    result = _run(DUE, [str(tmp_path / "missing.json")])
    assert result.returncode == 0
    assert result.stdout.strip() == "due never-reviewed"


def test_fresh_latch_is_ok_and_old_latch_is_due(tmp_path: Path) -> None:
    state = tmp_path / "last-review.json"
    result = _run(
        RECORD,
        ["--model", "Grok 4.7", "--note", "docs/scratch/example.md", "--generation", "1", "--state", str(state)],
    )
    assert result.returncode == 0, result.stderr
    doc = json.loads(state.read_text(encoding="utf-8"))
    assert doc["model"] == "Grok 4.7"
    assert doc["framework_generation"] == 1
    ok = _run(DUE, [str(state)])
    assert ok.stdout.startswith("ok "), ok.stdout
    old = _run(DUE, [str(state)], env={"DR_REVIEW_MAX_AGE_SEC": "0"})
    assert old.stdout.startswith("due age "), old.stdout


def test_session_hook_is_quiet_when_fresh_and_speaks_when_missing(tmp_path: Path) -> None:
    missing = _run(HOOK, [], env={"DR_REVIEW_STATE": str(tmp_path / "nope.json")})
    assert missing.returncode == 0
    message = json.loads(missing.stdout)
    assert "DR posture review is due" in message["systemMessage"]
    state = tmp_path / "last.json"
    assert _run(
        RECORD,
        ["--model", "Grok 4.7", "--note", "n", "--generation", "1", "--state", str(state)],
    ).returncode == 0
    fresh = _run(HOOK, [], env={"DR_REVIEW_STATE": str(state)})
    assert fresh.returncode == 0
    assert fresh.stdout.strip() == ""
