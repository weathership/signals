#!/usr/bin/env python3
"""Publish the hub Iroh socket in Cloudflare DNS.

The TXT record is ``v=signals-iroh1 endpoint=<id> port=<udp>`` on
``WARP_FQDN``. The matching A record is the Warp CGNAT address, DNS-only.
Neither record carries the secret or the pinned peer id.

``publish`` upserts both. ``unpublish`` deletes only the TXT, so a listener
restart does not withdraw the host address. ``retire`` deletes both records
this tool marked with the comment ``signals-iroh``.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

COMMENT = "signals-iroh"
TXT_VERSION = "v=signals-iroh1"
TTL = 120
ENDPOINT_RE = re.compile(r"^[A-Za-z0-9]{8,128}$")
_TOKEN_RE = re.compile(r"(endpoint|port)=([^\s]+)")


class DnsError(Exception):
    pass


def in_warp_cgnat(ip: str) -> bool:
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return False
    return numbers[0] == 100 and 96 <= numbers[1] <= 111 and all(0 <= n <= 255 for n in numbers)


def format_txt(endpoint_id: str, port: int) -> str:
    if not ENDPOINT_RE.match(endpoint_id):
        raise DnsError("endpoint id is not a token")
    if port < 1 or port > 65535:
        raise DnsError("port is out of range")
    return f"{TXT_VERSION} endpoint={endpoint_id} port={port}"


def parse_txt(text: str) -> tuple[str, int]:
    body = text.strip().strip('"')
    if not body.startswith(TXT_VERSION + " "):
        raise DnsError("TXT is not a signals-iroh record")
    fields = dict(_TOKEN_RE.findall(body))
    if set(fields) != {"endpoint", "port"}:
        raise DnsError("TXT must contain only endpoint and port")
    endpoint = fields["endpoint"]
    if not ENDPOINT_RE.match(endpoint):
        raise DnsError("TXT endpoint id is not a token")
    try:
        port = int(fields["port"])
    except ValueError as exc:
        raise DnsError("TXT port is not a number") from exc
    if port < 1 or port > 65535:
        raise DnsError("TXT port is out of range")
    if format_txt(endpoint, port) != body:
        raise DnsError("TXT has extra material")
    return endpoint, port


def read_state(path: Path) -> tuple[str, str, int]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    endpoint = values.get("endpoint_id", "")
    bind = values.get("bind", "")
    if ":" not in bind:
        raise DnsError("state file has no bind address")
    host, port_text = bind.rsplit(":", 1)
    try:
        port = int(port_text)
    except ValueError as exc:
        raise DnsError("state file port is not a number") from exc
    if not in_warp_cgnat(host):
        raise DnsError("state file address is not in the Warp CGNAT range")
    format_txt(endpoint, port)
    return endpoint, host, port


def load_key(name: str, env_file: Path | None) -> str:
    value = os.environ.get(name, "").strip()
    if value:
        return value
    if env_file is None or not env_file.is_file():
        return ""
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw = line.split("=", 1)
        if key.strip() == name:
            return raw.strip().strip('"').strip("'")
    return ""


def _request(token: str, method: str, url: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "authorization": f"Bearer {token}",
            "content-type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise DnsError(f"Cloudflare {method} failed: HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise DnsError(f"Cloudflare {method} failed: {exc.reason}") from exc
    if not payload.get("success", False):
        raise DnsError(f"Cloudflare {method} was not successful")
    return payload


def list_named(token: str, zone_id: str, name: str) -> list[dict]:
    query = urllib.parse.urlencode({"name": name})
    url = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records?{query}"
    payload = _request(token, "GET", url)
    return [record for record in payload.get("result") or [] if record.get("name") == name]


def is_our_txt(record: dict) -> bool:
    if record.get("type") != "TXT":
        return False
    if record.get("comment") == COMMENT:
        return True
    try:
        parse_txt(str(record.get("content") or ""))
    except DnsError:
        return False
    return True


def a_records_block_publish(records: list[dict]) -> bool:
    return any(
        record.get("type") == "A" and not in_warp_cgnat(str(record.get("content") or ""))
        for record in records
    )


def upsert(token: str, zone_id: str, name: str, kind: str, content: str, existing: list[dict]) -> str:
    body = {
        "type": kind,
        "name": name,
        "content": content,
        "ttl": TTL,
        "comment": COMMENT,
    }
    if kind == "A":
        body["proxied"] = False
    match = next((record for record in existing if record.get("type") == kind), None)
    if match and match.get("id"):
        url = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records/{match['id']}"
        _request(token, "PUT", url, body)
        return "updated"
    url = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records"
    _request(token, "POST", url, body)
    return "created"


def delete_records(token: str, zone_id: str, records: list[dict]) -> int:
    removed = 0
    for record in records:
        record_id = record.get("id")
        if not record_id:
            continue
        url = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records/{record_id}"
        _request(token, "DELETE", url)
        removed += 1
    return removed


def _credentials() -> tuple[str, str, str]:
    env_file = Path(os.environ.get("SIGNALS_IROH_DNS_ENV", str(Path.home() / "local" / ".env")))
    token = load_key("CLOUDFLARE_API_TOKEN", env_file)
    zone_id = load_key("CLOUDFLARE_ZONE_ID", env_file)
    name = load_key("WARP_FQDN", env_file)
    if not token or not zone_id or not name:
        raise DnsError("CLOUDFLARE_API_TOKEN, CLOUDFLARE_ZONE_ID, and WARP_FQDN are required")
    return token, zone_id, name


def publish(state_path: Path) -> None:
    endpoint, host, port = read_state(state_path)
    token, zone_id, name = _credentials()
    existing = list_named(token, zone_id, name)
    if a_records_block_publish(existing):
        raise DnsError("refusing to replace an A record outside the Warp CGNAT range")
    a_status = upsert(
        token,
        zone_id,
        name,
        "A",
        host,
        [record for record in existing if record.get("type") == "A"],
    )
    txt_status = upsert(
        token,
        zone_id,
        name,
        "TXT",
        format_txt(endpoint, port),
        [record for record in existing if is_our_txt(record)],
    )
    print(f"signals-iroh dns: A {a_status}, TXT {txt_status} {name} port {port}")


def unpublish() -> None:
    token, zone_id, name = _credentials()
    txts = [record for record in list_named(token, zone_id, name) if is_our_txt(record)]
    removed = delete_records(token, zone_id, txts)
    print(f"signals-iroh dns: removed {removed} TXT record(s) on {name}")


def retire() -> None:
    token, zone_id, name = _credentials()
    owned = [
        record
        for record in list_named(token, zone_id, name)
        if is_our_txt(record)
        or (
            record.get("type") == "A"
            and record.get("comment") == COMMENT
            and in_warp_cgnat(str(record.get("content") or ""))
        )
    ]
    removed = delete_records(token, zone_id, owned)
    print(f"signals-iroh dns: retired {removed} record(s) on {name}")


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in {"publish", "unpublish", "retire"}:
        print("usage: signals_iroh_dns.py publish [STATE] | unpublish | retire", file=sys.stderr)
        return 2
    try:
        if argv[1] == "publish":
            state = Path(argv[2]) if len(argv) > 2 else Path(
                os.environ.get("SIGNALS_IROH_STATE_FILE", "")
            )
            if not str(state):
                raise DnsError("SIGNALS_IROH_STATE_FILE is required")
            publish(state)
        elif argv[1] == "unpublish":
            unpublish()
        else:
            retire()
    except DnsError as exc:
        print(f"signals-iroh dns: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
