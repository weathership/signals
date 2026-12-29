# Inference spans in the warehouse

One ModelStreamInfer is three OpenInference spans, not one span per token.
`inference.forward` is the Signals copy. `inference.generate` and
`inference.vllm` are the Gaius handler and the private model read. They share
a W3C traceparent. Video bytes and the vLLM URL are omitted. Text fields are
capped at 8192 characters.

Rows append to `signals_dataproducts.inference_span_tier1` at
`s3://signals-dataproducts/iceberg/signals_dataproducts/inference_span_tier1`.
PyArrow is a core dependency so the Signals engine venv can append. A failed
append logs `#OT.00000001.NOWRITE` and does not change the token stream.
