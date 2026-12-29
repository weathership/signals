"""OpenInference spans for one inference call, stored in the Signals warehouse.

Phoenix reads ``openinference.span.kind``, ``input.value``, ``output.value``,
and the ``llm.*`` attributes. This module keeps that document and writes one
row per span to ``signals_dataproducts.inference_span_tier1`` on RustFS.

A call is three spans, not one span per token:

- ``inference.forward`` (CHAIN) on the Signals node
- ``inference.generate`` (CHAIN) on Gaius
- ``inference.vllm`` (LLM) around the private model read

Video bytes and the vLLM URL are not attributes.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("signals.ops.inference_trace")

GURU_NOWRITE = "#OT.00000001.NOWRITE"
GURU_NODEPS = "#OT.00000002.NODEPS"
GURU_BACKLOG = "#OT.00000003.TRACEBACKLOG"

TEXT_CAP = 8192
QUEUE_CAP = 64
PROJECT = "gaius"

COLUMNS: list[tuple[str, str, bool, str]] = [
    ("epoch_hour", "int", True, "UTC hour of start_time"),
    ("trace_id", "string", True, "W3C trace id, 32 hex"),
    ("span_id", "string", True, "W3C span id, 16 hex"),
    ("parent_id", "string", False, "parent span id; empty is the root"),
    ("name", "string", True, "inference.forward | inference.generate | inference.vllm"),
    ("span_kind", "string", True, "OpenInference span kind: CHAIN or LLM"),
    ("start_time", "string", True, "UTC RFC3339"),
    ("end_time", "string", True, "UTC RFC3339"),
    ("status_code", "string", True, "OK or ERROR"),
    ("status_message", "string", False, ""),
    ("input_value", "string", False, "OpenInference input.value"),
    ("input_mime_type", "string", False, "text/plain or application/json"),
    ("output_value", "string", False, "OpenInference output.value"),
    ("output_mime_type", "string", False, "text/plain or application/json"),
    ("llm_model_name", "string", False, "llm.model_name"),
    ("llm_system", "string", False, "llm.system"),
    ("llm_provider", "string", False, "llm.provider"),
    ("llm_finish_reason", "string", False, "why generation stopped"),
    ("llm_token_count_prompt", "long", False, "llm.token_count.prompt"),
    ("llm_token_count_completion", "long", False, "llm.token_count.completion"),
    ("llm_token_count_total", "long", False, "llm.token_count.total"),
    ("llm_input_messages", "string", False, "JSON list of message.role / message.content"),
    ("llm_output_messages", "string", False, "JSON list of message.role / message.content"),
    ("invocation_parameters", "string", False, "JSON invocation parameters, no URL"),
    ("metadata", "string", False, "JSON: capability, video_bytes, ttfb_ms, frames"),
    ("project", "string", True, "warehouse project; gaius"),
]

_DATA_URL = re.compile(r"data:[^;,\s]+;base64,[A-Za-z0-9+/=]+", re.IGNORECASE)
_PRIVATE_URL = re.compile(r"https?://(?:127\.0\.0\.1|localhost)(?::\d+)?\S*", re.IGNORECASE)

_queue: list[dict[str, Any]] = []
_lock = threading.Lock()
_worker_started = False
_test_sink: list[dict[str, Any]] | None = None


def scrub(text: str) -> str:
    """Drop inline video payloads and loopback URLs. Leave other text."""
    cleaned = _DATA_URL.sub("[video omitted]", text or "")
    return _PRIVATE_URL.sub("[endpoint omitted]", cleaned)


def bounded(text: str, limit: int = TEXT_CAP) -> tuple[str, bool]:
    raw = text or ""
    if len(raw) <= limit:
        return raw, False
    return raw[:limit], True


def new_trace_id() -> str:
    return os.urandom(16).hex()


def new_span_id() -> str:
    return os.urandom(8).hex()


def traceparent(trace_id: str, span_id: str) -> str:
    return f"00-{trace_id}-{span_id}-01"


def parse_traceparent(value: str) -> tuple[str, str] | None:
    parts = (value or "").strip().split("-")
    if len(parts) != 4 or parts[0] != "00":
        return None
    trace_id, span_id = parts[1], parts[2]
    if len(trace_id) != 32 or len(span_id) != 16:
        return None
    if not all(c in "0123456789abcdef" for c in trace_id + span_id):
        return None
    return trace_id, span_id


def stamp(moment: datetime | None = None) -> datetime:
    current = moment or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def rfc3339(moment: datetime) -> str:
    return stamp(moment).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def epoch_hour(moment: datetime) -> int:
    return int(stamp(moment).timestamp() // 3600)


def make_span(
    *,
    trace_id: str,
    span_id: str,
    parent_id: str,
    name: str,
    span_kind: str,
    start: datetime,
    end: datetime,
    status_code: str,
    status_message: str = "",
    input_value: str = "",
    input_mime_type: str = "text/plain",
    output_value: str = "",
    output_mime_type: str = "text/plain",
    llm_model_name: str = "",
    llm_system: str = "",
    llm_provider: str = "",
    llm_finish_reason: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    input_messages: list[dict[str, str]] | None = None,
    output_messages: list[dict[str, str]] | None = None,
    invocation: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One warehouse row. Text fields are scrubbed and capped."""
    in_text, in_cut = bounded(scrub(input_value))
    out_text, out_cut = bounded(scrub(output_value))
    meta = dict(metadata or {})
    if in_cut or out_cut:
        meta["truncated"] = True
        meta["input_chars"] = len(input_value or "")
        meta["output_chars"] = len(output_value or "")
    total = int(prompt_tokens or 0) + int(completion_tokens or 0)
    return {
        "epoch_hour": epoch_hour(start),
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_id": parent_id or "",
        "name": name,
        "span_kind": span_kind,
        "start_time": rfc3339(start),
        "end_time": rfc3339(end),
        "status_code": status_code,
        "status_message": scrub(status_message)[:500],
        "input_value": in_text,
        "input_mime_type": input_mime_type or "text/plain",
        "output_value": out_text,
        "output_mime_type": output_mime_type or "text/plain",
        "llm_model_name": llm_model_name or "",
        "llm_system": llm_system or "",
        "llm_provider": llm_provider or "",
        "llm_finish_reason": llm_finish_reason or "",
        "llm_token_count_prompt": int(prompt_tokens or 0),
        "llm_token_count_completion": int(completion_tokens or 0),
        "llm_token_count_total": total,
        "llm_input_messages": json.dumps(input_messages or [], separators=(",", ":")),
        "llm_output_messages": json.dumps(output_messages or [], separators=(",", ":")),
        "invocation_parameters": json.dumps(invocation or {}, sort_keys=True, separators=(",", ":")),
        "metadata": json.dumps(meta, sort_keys=True, separators=(",", ":")),
        "project": PROJECT,
    }


def phoenix_record(row: dict[str, Any]) -> dict[str, Any]:
    """The column names Phoenix's TraceDataset reads for one span."""
    record: dict[str, Any] = {
        "name": row["name"],
        "context.trace_id": row["trace_id"],
        "context.span_id": row["span_id"],
        "parent_id": row.get("parent_id") or None,
        "span_kind": row["span_kind"],
        "start_time": row["start_time"],
        "end_time": row["end_time"],
        "status_code": row["status_code"],
        "status_message": row.get("status_message") or "",
        "attributes.openinference.span.kind": row["span_kind"],
        "attributes.input.value": row.get("input_value") or "",
        "attributes.input.mime_type": row.get("input_mime_type") or "text/plain",
        "attributes.output.value": row.get("output_value") or "",
        "attributes.output.mime_type": row.get("output_mime_type") or "text/plain",
        "attributes.metadata": row.get("metadata") or "{}",
    }
    if row.get("llm_model_name"):
        record["attributes.llm.model_name"] = row["llm_model_name"]
        record["attributes.llm.system"] = row.get("llm_system") or "vllm"
        record["attributes.llm.provider"] = row.get("llm_provider") or "vllm"
        record["attributes.llm.finish_reason"] = row.get("llm_finish_reason") or ""
        record["attributes.llm.token_count.prompt"] = int(row.get("llm_token_count_prompt") or 0)
        record["attributes.llm.token_count.completion"] = int(row.get("llm_token_count_completion") or 0)
        record["attributes.llm.token_count.total"] = int(row.get("llm_token_count_total") or 0)
        record["attributes.llm.invocation_parameters"] = row.get("invocation_parameters") or "{}"
        record["attributes.llm.input_messages"] = json.loads(row.get("llm_input_messages") or "[]")
        record["attributes.llm.output_messages"] = json.loads(row.get("llm_output_messages") or "[]")
    return record


def message(role: str, content: str) -> dict[str, str]:
    text, _cut = bounded(scrub(content))
    return {"message.role": role, "message.content": text}


def _arrow_table(rows: list[dict[str, Any]]):
    import pyarrow as pa

    def field(name: str, typ, required: bool):
        return pa.field(name, typ, nullable=not required)

    schema = pa.schema(
        [
            field("epoch_hour", pa.int32(), True),
            field("trace_id", pa.string(), True),
            field("span_id", pa.string(), True),
            field("parent_id", pa.string(), False),
            field("name", pa.string(), True),
            field("span_kind", pa.string(), True),
            field("start_time", pa.string(), True),
            field("end_time", pa.string(), True),
            field("status_code", pa.string(), True),
            field("status_message", pa.string(), False),
            field("input_value", pa.string(), False),
            field("input_mime_type", pa.string(), False),
            field("output_value", pa.string(), False),
            field("output_mime_type", pa.string(), False),
            field("llm_model_name", pa.string(), False),
            field("llm_system", pa.string(), False),
            field("llm_provider", pa.string(), False),
            field("llm_finish_reason", pa.string(), False),
            field("llm_token_count_prompt", pa.int64(), False),
            field("llm_token_count_completion", pa.int64(), False),
            field("llm_token_count_total", pa.int64(), False),
            field("llm_input_messages", pa.string(), False),
            field("llm_output_messages", pa.string(), False),
            field("invocation_parameters", pa.string(), False),
            field("metadata", pa.string(), False),
            field("project", pa.string(), True),
        ]
    )
    return pa.Table.from_pylist(rows, schema=schema)


def _append_inprocess(rows: list[dict[str, Any]]) -> None:
    from signals.ops.iceberg_register import (
        INFERENCE_SPAN_TABLE,
        NAMESPACE,
        load_polaris_catalog,
        register_inference_span_table,
    )

    register_inference_span_table()
    table = load_polaris_catalog().load_table(f"{NAMESPACE}.{INFERENCE_SPAN_TABLE}")
    table.append(_arrow_table(rows))


def _trace_python() -> str:
    explicit = (os.environ.get("SIGNALS_TRACE_PYTHON") or "").strip()
    if explicit:
        return explicit
    roots = [
        (os.environ.get("GAIUS_ROOT") or "").strip(),
        str(Path(os.environ.get("HOME") or "") / "local/src/zndx/gaius"),
    ]
    for root in roots:
        if not root:
            continue
        candidate = Path(root) / ".devenv" / "state" / "venv" / "bin" / "python"
        if candidate.is_file():
            return str(candidate)
    return ""


def _append_via_subprocess(rows: list[dict[str, Any]]) -> None:
    python = _trace_python()
    if not python:
        raise RuntimeError(
            f"{GURU_NODEPS} pyarrow is not installed and SIGNALS_TRACE_PYTHON is unset"
        )
    src = str(Path(__file__).resolve().parents[2])
    env = os.environ.copy()
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["SIGNALS_TRACE_INPROCESS"] = "1"
    proc = subprocess.run(
        [python, "-m", "signals.ops.inference_trace"],
        input=json.dumps(rows),
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
        env=env,
        cwd=str(Path(__file__).resolve().parents[3]),
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "")[-400:]
        raise RuntimeError(f"{GURU_NOWRITE} writer exit {proc.returncode}: {detail}")


def append_spans(rows: list[dict[str, Any]]) -> None:
    """Append finished spans. Raises on failure; does not invent a row."""
    if not rows:
        return
    if os.environ.get("SIGNALS_TRACE_INPROCESS") == "1":
        _append_inprocess(rows)
        return
    try:
        import pyarrow  # noqa: F401
    except ModuleNotFoundError:
        _append_via_subprocess(rows)
        return
    _append_inprocess(rows)


def submit_spans(rows: list[dict[str, Any]]) -> None:
    """Queue spans from a request thread. The warehouse write is not on that thread."""
    if not rows:
        return
    if os.environ.get("PYTEST_CURRENT_TEST"):
        if _test_sink is not None:
            _test_sink.extend(rows)
        return
    global _worker_started
    with _lock:
        if len(_queue) + len(rows) > QUEUE_CAP:
            ids = ",".join(row.get("trace_id", "") for row in rows)
            log.error("%s queue full; not saved %s", GURU_BACKLOG, ids)
            return
        _queue.extend(rows)
        if not _worker_started:
            _worker_started = True
            threading.Thread(target=_flush_loop, name="inference-trace", daemon=True).start()


def _flush_loop() -> None:
    while True:
        with _lock:
            batch = list(_queue)
            _queue.clear()
        if batch:
            try:
                append_spans(batch)
                log.info("inference trace wrote %s spans", len(batch))
            except Exception as exc:  # noqa: BLE001 — the call already finished; the miss must be visible
                ids = ",".join(row.get("trace_id", "") for row in batch)
                log.error("%s %s traces=%s", GURU_NOWRITE, exc, ids)
        threading.Event().wait(1.0)


def main() -> None:
    rows = json.load(sys.stdin)
    if not isinstance(rows, list):
        raise SystemExit(f"{GURU_NOWRITE} stdin is not a span list")
    os.environ["SIGNALS_TRACE_INPROCESS"] = "1"
    _append_inprocess(rows)


if __name__ == "__main__":
    main()
