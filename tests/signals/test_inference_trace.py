"""OpenInference inference spans stay small and omit the private model URL."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from signals.ops.inference_trace import (
    make_span,
    parse_traceparent,
    phoenix_record,
    scrub,
    traceparent,
)


def test_scrub_drops_video_payloads_and_loopback_urls() -> None:
    raw = "see data:video/mp4;base64,AAAA and http://127.0.0.1:8080/v1/chat/completions"
    cleaned = scrub(raw)
    assert "base64" not in cleaned
    assert "8080" not in cleaned
    assert "see" in cleaned


def test_phoenix_record_uses_openinference_names() -> None:
    start = datetime(2026, 12, 29, 21, 36, 52, tzinfo=timezone.utc)
    end = datetime(2026, 12, 29, 21, 37, 4, tzinfo=timezone.utc)
    row = make_span(
        trace_id="ab" * 16,
        span_id="cd" * 8,
        parent_id="",
        name="inference.vllm",
        span_kind="LLM",
        start=start,
        end=end,
        status_code="OK",
        input_value="What happens in this clip?",
        output_value="an excavator digs",
        llm_model_name="Qwen/Qwen3.8-27B",
        llm_system="vllm",
        llm_provider="vllm",
        llm_finish_reason="stop",
        prompt_tokens=972,
        completion_tokens=180,
        input_messages=[{"message.role": "user", "message.content": "What happens in this clip?"}],
        output_messages=[{"message.role": "assistant", "message.content": "an excavator digs"}],
        invocation={"max_tokens": 200000, "temperature": 0},
        metadata={"capability": "thinking", "video_bytes": 12000, "video_mime": "video/mp4"},
    )
    record = phoenix_record(row)
    assert record["attributes.openinference.span.kind"] == "LLM"
    assert record["attributes.llm.model_name"] == "Qwen/Qwen3.8-27B"
    assert record["attributes.llm.token_count.prompt"] == 972
    assert record["attributes.llm.token_count.total"] == 1152
    assert record["attributes.input.value"] == "What happens in this clip?"
    assert record["span_kind"] == "LLM"
    blob = json.dumps(record)
    assert "base64" not in blob
    assert "8080" not in blob
    assert json.loads(row["metadata"])["video_bytes"] == 12000


def test_long_text_is_capped_and_marked() -> None:
    row = make_span(
        trace_id="ab" * 16,
        span_id="cd" * 8,
        parent_id="",
        name="inference.vllm",
        span_kind="LLM",
        start=datetime.now(timezone.utc),
        end=datetime.now(timezone.utc),
        status_code="OK",
        output_value="x" * 9000,
    )
    assert len(row["output_value"]) == 8192
    assert json.loads(row["metadata"])["truncated"] is True
    assert json.loads(row["metadata"])["output_chars"] == 9000


def test_traceparent_round_trip() -> None:
    header = traceparent("ab" * 16, "cd" * 8)
    assert parse_traceparent(header) == ("ab" * 16, "cd" * 8)
    assert parse_traceparent("nope") is None
