"""Process-local S2S roster for Engine/Announce.

The lab peer-contract is the durable lattice. A remote entity (a Massed
Compute engine after SSH bootstrap, or the opslab laptop after a git clone)
does not have that file. Once it has joined Warp it calls Announce on this
hub. The hint lives only in this process, expires with its TTL, and is
merged into ServerQuery PEERS. Nothing here is written to Atlas.

``engine_target`` is either ``host:port`` or
``iroh:<endpoint_id>@<warp_host>:<udp_port>``. An ``iroh:`` target is not a
TCP gRPC address. Callers must not open an insecure channel to it.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass

from signals.engine.generated.zndx.engine.v1 import engine_pb2
from signals.engine.s2s import is_loopback_host

GURU = "#S2S.PEERJOIN"
DEFAULT_TTL_S = 90
MIN_TTL_S = 15
MAX_TTL_S = 600

_ENDPOINT_ID = re.compile(r"^[A-Za-z0-9]{8,128}$")
_HOST = re.compile(r"^[A-Za-z0-9._-]{1,253}$")


@dataclass(frozen=True)
class _Hint:
    project: str
    target: str
    expires_at: float
    ttl_seconds: int


def _split_host_port(text: str) -> tuple[str, str] | None:
    raw = text.strip()
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0 or not raw[end:].startswith("]:") or raw.count(":") < 2:
            return None
        host, port = raw[1:end], raw[end + 2 :]
    else:
        if raw.count(":") != 1:
            return None
        host, port = raw.split(":", 1)
    if not host or not port.isdigit():
        return None
    number = int(port)
    if number < 1 or number > 65535:
        return None
    return host, port


def explain_target(target: str) -> str | None:
    """Return a refusal reason, or None when the target may be recorded."""
    text = (target or "").strip()
    if not text:
        return "empty engine_target"
    lower = text.lower()
    if lower.startswith(("http://", "https://", "grpc://")):
        return "engine_target is not a UI or scheme URL"
    if lower.startswith("iroh:"):
        body = text[5:]
        if body.count("@") != 1:
            return "iroh target must be iroh:<endpoint_id>@<warp_host>:<udp_port>"
        endpoint_id, warp = body.split("@", 1)
        if not _ENDPOINT_ID.match(endpoint_id):
            return "iroh endpoint id is not a token"
        parsed = _split_host_port(warp)
        if parsed is None:
            return "iroh warp address is not host:port"
        host, _port = parsed
        if is_loopback_host(host) or not _HOST.match(host.strip("[]")):
            return "iroh warp address must be a reachable Warp host"
        return None
    parsed = _split_host_port(text)
    if parsed is None:
        return "engine_target is not host:port"
    host, _port = parsed
    if is_loopback_host(host):
        return "engine_target must not be loopback"
    if not _HOST.match(host.strip("[]")):
        return "engine_target host is not a hostname or address"
    return None


class PeerDirectory:
    """TTL roster keyed by project. A later Announce for the same project replaces it."""

    def __init__(self, project: str = "signals", *, now=None) -> None:
        self.project = (project or "signals").strip() or "signals"
        self._now = now or time.monotonic
        self._lock = threading.Lock()
        self._rows: dict[str, _Hint] = {}

    def announce(self, request) -> engine_pb2.AnnounceAck:
        project = (getattr(request, "project", "") or "").strip()
        target = (getattr(request, "engine_target", "") or "").strip()
        if not project:
            return engine_pb2.AnnounceAck(accepted=False, ttl_seconds=0, error=f"{GURU} empty project")
        if project == self.project:
            return engine_pb2.AnnounceAck(
                accepted=False, ttl_seconds=0, error=f"{GURU} self-announce"
            )
        reason = explain_target(target)
        if reason:
            return engine_pb2.AnnounceAck(accepted=False, ttl_seconds=0, error=f"{GURU} {reason}")
        asked = int(getattr(request, "ttl_seconds", 0) or 0)
        ttl = DEFAULT_TTL_S if asked <= 0 else max(MIN_TTL_S, min(MAX_TTL_S, asked))
        hint = _Hint(
            project=project,
            target=target,
            expires_at=self._now() + ttl,
            ttl_seconds=ttl,
        )
        with self._lock:
            self._rows[project] = hint
        return engine_pb2.AnnounceAck(accepted=True, ttl_seconds=ttl, error="")

    def live(self) -> list[tuple[str, str]]:
        now = self._now()
        with self._lock:
            dead = [key for key, row in self._rows.items() if row.expires_at <= now]
            for key in dead:
                del self._rows[key]
            return [(row.project, row.target) for row in self._rows.values()]


def merge_peer_hints(
    configured: list[tuple[str, str]],
    announced: list[tuple[str, str]],
) -> list[engine_pb2.PeerHint]:
    """Configured lattice plus live announces. A live announce wins on project."""
    by_project = {project: target for project, target in configured}
    for project, target in announced:
        by_project[project] = target
    return [
        engine_pb2.PeerHint(project=project, target=target)
        for project, target in by_project.items()
    ]
