# TXT is the primary Iroh record

Dialers with `OPSLAB_IROH_PEER_NAME` take the endpoint id and UDP port from
the `v=signals-iroh1` TXT and the address from the `A` record. A configured
peer id that disagrees with the TXT fails closed. `OPSLAB_IROH_PEER_ADDR`
is used only when the TXT lookup is unavailable. An A record outside
`100.96.0.0/12` is rejected and does not fall back.
