"""Forward zndx.inference.v1.Inference to the peer that hosts the capability.

The Signals engine and the Iroh hub are one node. A stream that arrives
here is the stream the opslab engine opened. This module dials one
federation peer over zndx.engine.v1 and zndx.inference.v1, then copies
that peer's frames back onto the caller's stream. It does not dial vLLM
and it does not open a second inference service.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import grpc

from signals.engine.generated.zndx.engine.v1 import engine_pb2, engine_pb2_grpc
from signals.engine.generated.zndx.inference.v1 import inference_pb2, inference_pb2_grpc
from signals.engine.s2s import (
    CONTRACT,
    LATTICE_SKIP,
    advertise_host,
    is_loopback_host,
    repo_root,
)

GURU_NOHOST = "#OIP.00000001.NOHOST"
PROBE_TIMEOUT_S = 2.0
# gRPC's default ceiling is 4 MiB. A 16-PNG window is larger than that.
# The Gaius engine already accepts 100 MiB. This hop uses the same ceiling
# on the server that receives the laptop and on the channel that forwards.
OIP_MAX_MESSAGE_BYTES = 100 * 1024 * 1024


def grpc_message_options() -> tuple[tuple[str, int], ...]:
    """Send and receive ceiling for one OIP message, both directions."""
    return (
        ("grpc.max_send_message_length", OIP_MAX_MESSAGE_BYTES),
        ("grpc.max_receive_message_length", OIP_MAX_MESSAGE_BYTES),
    )

_MISS = frozenset(
    {
        grpc.StatusCode.UNIMPLEMENTED,
        grpc.StatusCode.UNAVAILABLE,
        grpc.StatusCode.NOT_FOUND,
        grpc.StatusCode.FAILED_PRECONDITION,
        grpc.StatusCode.DEADLINE_EXCEEDED,
    }
)


def no_host_message(capability: str, asked: list[str]) -> str:
    shown = ", ".join(asked) if asked else "none"
    return (
        f"{GURU_NOHOST} capability {capability or '?'} is not ready "
        f"on a federation peer; asked {shown}"
    )


def _split_host_port(target: str) -> tuple[str, str] | None:
    text = (target or "").strip()
    if not text or text.lower().startswith("iroh:") or text.count(":") != 1:
        return None
    host, port = text.split(":", 1)
    if not host or not port.isdigit():
        return None
    return host, port


def is_self_target(target: str, listen: str) -> bool:
    """True when ``target`` is this engine's own listen port."""
    got = _split_host_port(target)
    own = _split_host_port(listen)
    if got is None or own is None or got[1] != own[1]:
        return False
    host = got[0]
    if is_loopback_host(host) or host in {"0.0.0.0", "::"}:
        return True
    if host == own[0]:
        return True
    advertised = advertise_host()
    return bool(advertised) and host == advertised


def dialable(target: str, listen: str) -> bool:
    text = (target or "").strip()
    if text.lower().startswith("iroh:"):
        return False
    if _split_host_port(text) is None:
        return False
    return not is_self_target(text, listen)


def local_contract_targets(path: Path | None = None) -> list[tuple[str, str]]:
    """Lab lattice as loopback host:port. Announce supplies a foreign host.

    The contract stores ports, not hosts. On this machine those ports are
    the co-located engines, reached at 127.0.0.1. A foreign engine is the
    target it Announced, which this function does not rewrite.
    """
    if path is None:
        env = (os.environ.get("SIGNALS_PEER_CONTRACT") or "").strip()
        path = Path(env) if env else repo_root() / CONTRACT
    if not path.is_file():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    lattice = doc.get("engine_grpc_lattice") or {}
    self_name = (os.environ.get("SIGNALS_ENGINE_PROJECT") or "signals").strip()
    out: list[tuple[str, str]] = []
    for name, port in lattice.items():
        if name in LATTICE_SKIP or name == self_name or not isinstance(port, int):
            continue
        out.append((str(name), f"127.0.0.1:{port}"))
    return out


def inference_seeds(
    directory,
    listen: str,
    *,
    env_target: str | None = None,
    contract_peers: list[tuple[str, str]] | None = None,
) -> list[str]:
    """Dial targets in protocol order, skipping self and iroh addresses.

    Announce wins over the contract for the same project. An announced
    ``host:port`` is kept as written.
    """
    if env_target is None:
        env_target = os.environ.get("SIGNALS_ENGINE_TARGET") or ""
    if contract_peers is None:
        contract_peers = local_contract_targets()

    out: list[str] = []
    seen_projects: set[str] = set()
    seen_targets: set[str] = set()

    def add(project: str, target: str) -> None:
        key = (project or "").strip()
        text = (target or "").strip()
        if key and key in seen_projects:
            return
        if not dialable(text, listen) or text in seen_targets:
            return
        if key:
            seen_projects.add(key)
        seen_targets.add(text)
        out.append(text)

    if directory is not None:
        for project, target in directory.live():
            add(project, target)
    add("", env_target)
    for project, target in contract_peers:
        add(project, target)
    return out


def hosts_capability(status, capability: str) -> bool:
    """True when Status lists this capability and it is healthy.

    ``instruct`` does not match an endpoint whose capability is ``thinking``.
    """
    want = (capability or "").strip()
    if not want or status is None:
        return False
    for endpoint in status.endpoints:
        if not endpoint.healthy:
            continue
        # The caller may name a capability or the hosted model id.
        if endpoint.capability == want or endpoint.model == want:
            return True
    return False


def routing_frame(capability: str, request_id: str) -> inference_pb2.ModelInferResponse:
    """One progress frame. The detail is the capability, never a dial target."""
    payload = json.dumps({"phase": "routing", "detail": capability}, separators=(",", ":"))
    response = inference_pb2.ModelInferResponse(model_name=capability, id=request_id)
    tensor = response.outputs.add()
    tensor.name = "progress"
    tensor.datatype = "BYTES"
    tensor.shape.append(1)
    tensor.contents.bytes_contents.append(payload.encode("utf-8"))
    response.parameters["capability"].string_param = capability
    return response


def is_miss(exc: grpc.RpcError) -> bool:
    try:
        return exc.code() in _MISS
    except Exception:  # noqa: BLE001 — a peer that cannot name a code is a miss
        return True


class GrpcPeer:
    """One insecure channel. Engine/Status, then zndx.inference.v1 only."""

    def __init__(self, target: str, *, probe_timeout_s: float = PROBE_TIMEOUT_S) -> None:
        self.target = target
        self._probe_timeout_s = probe_timeout_s
        self._channel = grpc.insecure_channel(
            target,
            options=(("grpc.enable_http_proxy", 0), *grpc_message_options()),
        )
        self._engine = engine_pb2_grpc.EngineStub(self._channel)
        self._inference = inference_pb2_grpc.InferenceStub(self._channel)

    def close(self) -> None:
        self._channel.close()

    def status(self):
        return self._engine.Status(engine_pb2.StatusRequest(), timeout=self._probe_timeout_s)

    def model_ready(self, name: str) -> bool:
        response = self._inference.ModelReady(
            inference_pb2.ModelReadyRequest(name=name),
            timeout=self._probe_timeout_s,
        )
        return bool(response.ready)

    def model_metadata(self, request):
        return self._inference.ModelMetadata(request, timeout=self._probe_timeout_s)

    def model_infer(self, request):
        return self._inference.ModelInfer(request)

    def model_stream(self, requests, metadata=None):
        return self._inference.ModelStreamInfer(requests, metadata=metadata)


def open_grpc_peer(target: str) -> GrpcPeer:
    return GrpcPeer(target)
