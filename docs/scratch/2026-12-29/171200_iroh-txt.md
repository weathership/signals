# Iroh socket published in Cloudflare TXT

`signals-iroh` writes a DNS-only TXT on `tinybox.dev.vista.zndx.org` after bind:

```text
v=signals-iroh1 endpoint=cf7cfe0ad8037178038ed8a17c0b8c04c199573b9bed58d519c250f0735eb99a port=55592
```

TTL 120. The A record stays `100.96.0.4`. Stopping the listener deletes the TXT. The secret and the laptop endpoint id are not in the record. Public lookup confirmed the TXT.
