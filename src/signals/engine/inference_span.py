"""One CHAIN span for a forwarded ModelStreamInfer.

The span covers the time Signals holds the call. It does not cover each
frame. The trace id is the W3C parent Gaius attaches its child spans to.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from signals.ops.inference_trace import (
    make_span,
    message,
    new_span_id,
    new_trace_id,
    submit_spans,
    traceparent,
)


def _bytes_of(tensor) -> bytes:
    contents = getattr(tensor, "contents", None)
    if contents is None:
        return b""
    return b"".join(getattr(contents, "bytes_contents", []) or [])


def _param_str(frame, name: str) -> str:
    params = getattr(frame, "parameters", None)
    if params is None or name not in params:
        return ""
    return getattr(params[name], "string_param", "") or ""


def _param_int(frame, name: str) -> int:
    params = getattr(frame, "parameters", None)
    if params is None or name not in params:
        return 0
    return int(getattr(params[name], "int64_param", 0) or 0)


class ForwardTrace:
    """Collects one root span while frames are copied."""

    def __init__(self, request, peer: str) -> None:
        self.trace_id = new_trace_id()
        self.span_id = new_span_id()
        self.peer = peer
        self.started = datetime.now(timezone.utc)
        self.first_upstream: datetime | None = None
        self.frames: dict[str, int] = {}
        self.completion = ""
        self.reasoning = ""
        self.model = ""
        self.finish_reason = ""
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.capability = (getattr(request, "model_name", "") or "").strip()
        self.prompt = ""
        self.system = ""
        self.video_bytes = 0
        self.video_mime = ""
        self._closed = False
        self._read_request(request)

    def metadata(self) -> tuple[tuple[str, str], ...]:
        return (("traceparent", traceparent(self.trace_id, self.span_id)),)

    def note(self, frame) -> None:
        if self.first_upstream is None:
            self.first_upstream = datetime.now(timezone.utc)
        for tensor in getattr(frame, "outputs", []) or []:
            name = tensor.name or ""
            self.frames[name] = self.frames.get(name, 0) + 1
            text = _bytes_of(tensor).decode("utf-8", "replace")
            if name == "completion":
                self.completion = text
            elif name == "reasoning_content":
                self.reasoning = text
            elif name == "text_delta" and not self.completion:
                self.completion += text
            elif name == "reasoning_delta" and not self.reasoning:
                self.reasoning += text
        model = _param_str(frame, "model")
        if model:
            self.model = model
        finish = _param_str(frame, "finish_reason")
        if finish:
            self.finish_reason = finish
        prompt_tokens = _param_int(frame, "prompt_tokens")
        if prompt_tokens:
            self.prompt_tokens = prompt_tokens
        completion_tokens = _param_int(frame, "tokens_used")
        if completion_tokens:
            self.completion_tokens = completion_tokens

    def finish(self, *, status: str = "OK", message_text: str = "") -> None:
        if self._closed:
            return
        self._closed = True
        ended = datetime.now(timezone.utc)
        ttfb_ms = 0
        if self.first_upstream is not None:
            ttfb_ms = int((self.first_upstream - self.started).total_seconds() * 1000)
        output = self.completion
        mime = "text/plain"
        if self.reasoning:
            output = json.dumps(
                {"completion": self.completion, "reasoning": self.reasoning},
                separators=(",", ":"),
            )
            mime = "application/json"
        meta = {
            "capability": self.capability,
            "service": "signals",
            "peer": self.peer,
            "video_bytes": self.video_bytes,
            "video_mime": self.video_mime,
            "ttfb_ms": ttfb_ms,
            "frames": self.frames,
        }
        messages_in = []
        if self.system:
            messages_in.append(message("system", self.system))
        if self.prompt or self.video_bytes:
            messages_in.append(message("user", self.prompt))
        messages_out = []
        if self.completion or self.reasoning:
            messages_out.append(message("assistant", self.completion))
        row = make_span(
            trace_id=self.trace_id,
            span_id=self.span_id,
            parent_id="",
            name="inference.forward",
            span_kind="CHAIN",
            start=self.started,
            end=ended,
            status_code=status,
            status_message=message_text,
            input_value=self.prompt,
            input_mime_type="text/plain",
            output_value=output,
            output_mime_type=mime,
            llm_model_name=self.model,
            llm_finish_reason=self.finish_reason,
            prompt_tokens=self.prompt_tokens,
            completion_tokens=self.completion_tokens,
            input_messages=messages_in,
            output_messages=messages_out,
            metadata=meta,
        )
        submit_spans([row])

    def _read_request(self, request) -> None:
        params = getattr(request, "parameters", None)
        if params is not None and "content_type" in params:
            self.video_mime = getattr(params["content_type"], "string_param", "") or ""
        for tensor in getattr(request, "inputs", []) or []:
            raw = _bytes_of(tensor)
            if tensor.name == "video":
                self.video_bytes = len(raw)
            elif tensor.name == "prompt":
                self.prompt = raw.decode("utf-8", "replace")
            elif tensor.name == "system_prompt":
                self.system = raw.decode("utf-8", "replace")
