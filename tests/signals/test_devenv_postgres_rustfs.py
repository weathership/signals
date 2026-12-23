"""Devenv Postgres → RustFS key layout. No cluster and no network."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "devenv_postgres_rustfs.sh"
CONTRACT = ROOT / "config" / "platform" / "peer-contract.json"


def _run(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    merged.pop("SIGNALS_RUSTFS_URL", None)
    if env:
        merged.update(env)
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        cwd=ROOT,
        env=merged,
        text=True,
        capture_output=True,
        check=False,
    )


def test_contract_pins_loopback_rustfs_and_omits_role_passwords() -> None:
    spec = json.loads(CONTRACT.read_text(encoding="utf-8"))["devenv_postgres_backup"]
    assert spec["bucket"] == "signals-backup"
    assert spec["endpoint"] == "http://127.0.0.1:9010"
    assert spec["key_prefix"] == "projects/{project_id}/postgres/{stamp}/"
    assert spec["latest_key"] == "projects/{project_id}/postgres/LATEST"
    assert "--no-role-passwords" in spec["roles"]
    assert spec["keep_daily"] >= 1
    assert spec["required_databases"]["signals"] == ["signals", "ranger", "signals_catalog"]


def test_print_destination_uses_contract_not_aws_env() -> None:
    env = {
        "AWS_ENDPOINT_URL_S3": "http://s3.amazonaws.com",
        "AWS_ACCESS_KEY_ID": "not-the-rustfs-key",
        "AWS_PROFILE": "default",
    }
    result = _run(
        ["--print-destination", "--project", "aegir", "--stamp", "20261223T030000Z"],
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "s3://signals-backup/projects/aegir/postgres/20261223T030000Z/"


def test_engine_pg_port_peer_resolves_without_an_explicit_port() -> None:
    result = _run(
        ["--print-destination", "--project", "semantica", "--stamp", "20261223T030000Z"],
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == (
        "s3://signals-backup/projects/semantica/postgres/20261223T030000Z/"
    )


@pytest.mark.parametrize(
    "args",
    [
        ["--print-destination", "--project", "../aws", "--stamp", "20261223T030000Z"],
        ["--print-destination", "--project", "aegir", "--stamp", "latest"],
        ["--print-destination", "--project", "hermes", "--stamp", "20261223T030000Z"],
        ["--print-destination", "--project", "aegir"],
    ],
)
def test_refuses_bad_identity(args: list[str]) -> None:
    result = _run(args)
    assert result.returncode != 0
    assert "s3://" not in result.stdout


def test_refuses_endpoint_override() -> None:
    result = _run(
        ["--print-destination", "--project", "signals", "--stamp", "20261223T030000Z"],
        env={"SIGNALS_RUSTFS_URL": "https://s3.us-west-1.amazonaws.com"},
    )
    assert result.returncode != 0
    assert "s3://" not in result.stdout
    assert "refusing to retarget" in result.stderr
