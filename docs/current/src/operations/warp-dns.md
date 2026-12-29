# Warp DNS

The engine is given a Warp DNS name and nothing else about the address.
`WARP_FQDN` on this hub is `tinybox.dev.vista.zndx.org`. The dial and bind
addresses are discovered. A hostname is not a value for
`OPSLAB_IROH_PEER_ADDR`. That variable is a numeric `ip:port`.

## What is true on this hub

| Name | Resolves here to | Use |
|---|---|---|
| `tinybox.dev.vista.zndx.org` | `127.0.0.1` | Lab override. Local clients keep using loopback. |
| `CloudflareWARP` interface | `100.96.0.4/32` | The address a remote Warp peer must dial. |
| `tinybox.lan` | ISP IPv6 on the physical NIC | Not the Iroh socket. |

The hub does not discover its own bind address by resolving `WARP_FQDN`.
That lookup is the loopback override. The bind address is the IPv4 on the
`CloudflareWARP` interface. `processes.signals-iroh` (`devenv up`) and `signals-iroh.service` own the
hub socket. Both exec `scripts/signals_iroh_listen.sh`. The script reads
the IPv4 on `CloudflareWARP`, binds that address, and refuses to start
without `SIGNALS_IROH_PEER_ID`. A handshake from any other endpoint id is
closed before a stream is read. The secret and the pinned id live in
`~/.config/signals/iroh.env`, which is not in git. The process writes
`endpoint_id` and `bind` to `$XDG_RUNTIME_DIR/signals-iroh.state`. The UDP
port is `55592` unless `SIGNALS_IROH_UDP_PORT` is set. That is the port the
opslab laptop dials: `100.96.0.4:55592`.

A remote peer does the opposite. It is given the Warp DNS name, resolves
it, and dials `ip:port`. The answer has to be inside `100.96.0.0/12`.
Loopback, the physical NIC, and any other range are refused. The lookup
must not use this host's override of the vista name.

## Publishing the name

The Warp address changes when the tunnel reconnects. The DNS record is the
place that change is written. The record is DNS-only. Proxying is off.
Cloudflare's proxy cannot front a CGNAT address, and an orange-cloud name
would not be the socket the Iroh endpoint bound.

`scripts/signals_iroh_dns.py` writes both records after the socket binds,
using `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ZONE_ID`. The `A` record is
the Warp address, `proxied` false, TTL 120 seconds. The TXT record on the
same name is:

```text
v=signals-iroh1 endpoint=<endpoint id> port=<udp port>
```

That is the public endpoint id and the live port. The secret and the
pinned peer id are not in the record. An `A` record outside
`100.96.0.0/12` is left alone. Stopping the listener deletes the TXT.
`retire` also deletes the `A` record this tool marked `signals-iroh`. The
`Announce` target still carries the discovered `ip`, because the wire field
is `iroh:<endpoint_id>@<ip>:<udp-port>`, not the DNS name.

The TXT record is how peers learn the socket. A dialer with
`OPSLAB_IROH_PEER_NAME` set resolves the `A` and the TXT first, refuses an
address outside `100.96.0.0/12`, and dials `ip:port` from those records.
The connected endpoint id has to equal the TXT value. A configured
`OPSLAB_IROH_PEER_ID` that disagrees with the TXT is a failure, and the
manual address is not used instead. `OPSLAB_IROH_PEER_ADDR` is only the
fallback for when the TXT lookup itself is unavailable.

## Massed Compute, first boot

A new GPU host has a public address and no Warp name. SSH is the only path
until the following finish:

1. Install `cloudflare-warp` and enroll the device in the weathership Zero
   Trust organization. `warp-cli connect` until status is Connected.
2. Read the IPv4 on `CloudflareWARP`. That is the address to publish. Do
   not publish the public address Massed returned, and do not publish
   `tinybox.lan`.
3. Upsert the `A` record for this host's own Warp DNS name, DNS-only, as
   above. The engine process is then given that name and no IP.
4. Resolve the hub's Warp DNS name the same way, and require an address in
   `100.96.0.0/12`. That resolved address plus the hub endpoint id is the
   dial target. The secret was generated on this disk and is not in the
   record.
5. `Announce` the `iroh:` target. Heartbeat it. On
   `instances_terminate`, delete the DNS record and retire the Warp device.
   A leftover record sends the next dial to an address that no longer
   answers.

The fresh image uses the provider's resolver only long enough to reach
the package repository, the Cloudflare API, and the Warp enrollment
endpoints. It does not pin its new name to `127.0.0.1`. That override
exists on the lab hub so local services stay on loopback. It is not copied
to the rented host.
