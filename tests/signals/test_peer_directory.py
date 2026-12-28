"""S2S directory: Announce records a remote entity; PEERS publishes it."""

from __future__ import annotations

from signals.engine.generated.zndx.engine.v1 import engine_pb2
from signals.engine.peer_directory import (
    DEFAULT_TTL_S,
    MAX_TTL_S,
    PeerDirectory,
    merge_peer_hints,
)
from signals.engine.servicers.engine_status import SignalsEngineServicer


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_tcp_announce_is_recorded_and_replaces_the_contract_row() -> None:
    clock = _Clock()
    directory = PeerDirectory("signals", now=clock)
    ack = directory.announce(
        engine_pb2.PeerAnnounce(
            project="opslab",
            engine_target="laptop.warp.example:50551",
            ttl_seconds=0,
        )
    )
    assert ack.accepted
    assert ack.ttl_seconds == DEFAULT_TTL_S
    assert ack.error == ""
    merged = merge_peer_hints(
        [("opslab", "tinybox.example:19051"), ("gaius", "tinybox.example:50051")],
        directory.live(),
    )
    by_project = {hint.project: hint.target for hint in merged}
    assert by_project["opslab"] == "laptop.warp.example:50551"
    assert by_project["gaius"] == "tinybox.example:50051"


def test_iroh_announce_is_a_peer_and_not_a_tcp_port() -> None:
    directory = PeerDirectory("signals", now=_Clock())
    target = "iroh:abcdef0123456789@100.96.1.8:4433"
    ack = directory.announce(
        engine_pb2.PeerAnnounce(project="massed-i-9", engine_target=target, ttl_seconds=30)
    )
    assert ack.accepted
    assert ack.ttl_seconds == 30
    assert directory.live() == [("massed-i-9", target)]


def test_announce_refuses_empty_self_loopback_and_ui_urls() -> None:
    directory = PeerDirectory("signals", now=_Clock())
    refused = [
        engine_pb2.PeerAnnounce(project="", engine_target="tinybox.example:50551"),
        engine_pb2.PeerAnnounce(project="signals", engine_target="tinybox.example:50551"),
        engine_pb2.PeerAnnounce(project="opslab", engine_target="127.0.0.1:50551"),
        engine_pb2.PeerAnnounce(project="opslab", engine_target="http://tinybox.example:9889"),
        engine_pb2.PeerAnnounce(project="massed", engine_target="iroh:short@10.1.1.1:1"),
        engine_pb2.PeerAnnounce(
            project="massed", engine_target="iroh:abcdef0123456789@127.0.0.1:4433"
        ),
    ]
    for request in refused:
        ack = directory.announce(request)
        assert not ack.accepted
        assert ack.error.startswith("#S2S.PEERJOIN")
    assert directory.live() == []


def test_ttl_clamps_and_expiry_drops_the_hint() -> None:
    clock = _Clock()
    directory = PeerDirectory("signals", now=clock)
    ack = directory.announce(
        engine_pb2.PeerAnnounce(
            project="massed-i-9",
            engine_target="iroh:abcdef0123456789@100.96.1.8:4433",
            ttl_seconds=10_000,
        )
    )
    assert ack.ttl_seconds == MAX_TTL_S
    clock.now = MAX_TTL_S - 1
    assert directory.live()
    clock.now = MAX_TTL_S
    assert directory.live() == []


def test_servicer_publishes_announced_peers_on_server_query(monkeypatch) -> None:
    monkeypatch.setattr(
        "signals.engine.servicers.engine_status.configured_peers",
        lambda contract=None: [("gaius", "tinybox.example:50051")],
    )
    svc = SignalsEngineServicer("signals", yk=None)
    ack = svc.Announce(
        engine_pb2.PeerAnnounce(
            project="opslab",
            engine_target="iroh:abcdef0123456789@laptop.warp.example:4433",
        ),
        None,
    )
    assert ack.accepted
    resp = svc.ServerQuery(
        engine_pb2.ServerQueryRequest(kind=engine_pb2.SERVER_QUERY_KIND_PEERS),
        None,
    )
    assert {hint.project: hint.target for hint in resp.peers} == {
        "gaius": "tinybox.example:50051",
        "opslab": "iroh:abcdef0123456789@laptop.warp.example:4433",
    }
