# Warp DNS for the Iroh dial address

The engine is given `WARP_FQDN` (`tinybox.dev.vista.zndx.org` on this hub).
That name resolves to `127.0.0.1` here, which is the lab override. The Warp
interface is `100.96.0.4`. The laptop test uses that IP. A remote peer
resolves the name and keeps the answer only when it is inside `100.96.0.0/12`.

A Massed host publishes its own `CloudflareWARP` address as a DNS-only A
record through the Cloudflare DNS API, then is given the name and no IP.
Procedure: `docs/current/src/operations/warp-dns.md`.
