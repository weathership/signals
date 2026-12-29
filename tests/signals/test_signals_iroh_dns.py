"""The Iroh DNS TXT is the public endpoint id and the live UDP port."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "signals_iroh_dns.py"
_SPEC = importlib.util.spec_from_file_location("signals_iroh_dns", _PATH)
dns = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(dns)


def test_txt_round_trip_and_rejection_of_extra_fields() -> None:
    endpoint = "cf7cfe0ad8037178038ed8a17c0b8c04c199573b9bed58d519c250f0735eb99a"
    text = dns.format_txt(endpoint, 55592)
    assert dns.parse_txt(text) == (endpoint, 55592)
    assert dns.parse_txt(f'"{text}"') == (endpoint, 55592)
    try:
        dns.parse_txt(text + " peer=abcdef0123456789")
        raise AssertionError("allow-list was accepted")
    except dns.DnsError:
        pass


def test_cgnat_and_state_file(tmp_path: Path) -> None:
    assert dns.in_warp_cgnat("100.96.0.4")
    assert dns.in_warp_cgnat("100.111.255.255")
    assert not dns.in_warp_cgnat("100.95.0.1")
    assert not dns.in_warp_cgnat("127.0.0.1")
    state = tmp_path / "state"
    state.write_text(
        "endpoint_id=abcdef0123456789\nbind=100.96.0.4:55592\n"
    )
    assert dns.read_state(state) == ("abcdef0123456789", "100.96.0.4", 55592)


def test_a_record_outside_cgnat_blocks_publish() -> None:
    records = [
        {"type": "A", "content": "203.0.113.9"},
        {"type": "TXT", "content": "v=signals-iroh1 endpoint=abcdef0123456789 port=1"},
    ]
    assert dns.a_records_block_publish(records)
    assert dns.is_our_txt(records[1])
    assert not dns.is_our_txt({"type": "TXT", "content": "v=spf1 -all"})
