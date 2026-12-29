# One node, one protocol

The Iroh hub and the Signals engine are one node. The opslab engine attaches
over Iroh. Signals is the only caller of Gaius's one `zndx.inference.v1`
implementation. vLLM frames return on that stream, through Signals, into
Iroh. Gaius does not dial the laptop. Spec: signals-protocol `oip_stream.md`
and `~/local/src/zndx/gaius/build/2026-12-29-174915_gaius-oip-over-iroh.md`.
