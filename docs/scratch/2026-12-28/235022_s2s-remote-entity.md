# S2S directory accepts a remote entity

The Signals hub now serves `Engine/Announce`. A Massed host (SSH bootstrap)
and the opslab laptop (git clone) use the same join after they are on Warp.
The roster is process-local, keyed by project, and TTL'd (default 90s, clamp
15–600). It is not written to Atlas.

`ServerQuery PEERS` is the peer-contract lattice plus live hints. A live hint
replaces the contract row for that project. `engine_target` is `host:port` or
`iroh:<endpoint_id>@<warp_host>:<udp_port>`. An `iroh:` target is not a TCP
port. Empty project, self-announce, loopback, and UI URLs are refused.

The Iroh listener and the dial helper are not in this change. Bootstrap still
hands the announcer only the hub's endpoint id and Warp address.
