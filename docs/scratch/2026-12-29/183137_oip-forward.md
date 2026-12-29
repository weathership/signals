# OIP forward on the Signals node

The Iroh hub splices each `signals-grpc/1` stream onto `127.0.0.1:50551`.
The Signals engine now answers `zndx.inference.v1.Inference` by forwarding
to the peer that hosts the capability. It dials `zndx.engine.v1.Engine/Status`,
then `ModelReady` and `ModelStreamInfer` on `zndx.inference.v1.Inference`.
It does not call `inference.GRPCInferenceService`.

Seeds are the Announce directory, then `SIGNALS_ENGINE_TARGET`, then the
peer-contract ports on `127.0.0.1`. An announced `host:port` is dialed as
written. A contract row is loopback because those ports are the engines on
this machine. `iroh:` targets are not TCP-dialed.

The first frame on the caller's stream is `progress`
`{"phase":"routing","detail":"<capability>"}`. Later frames are the host's
frames, unchanged. The dial target stays in the engine log.

Live check on 2026-12-29 after the engine recycle (pid 4046206): a
`ModelStreamInfer` for `thinking` on `127.0.0.1:50551` returned routing,
then Gaius `generating`, reasoning deltas, `text_delta` / `completion`
`pong`, `finish_reason=stop`, model `Qwen/Qwen3.8-27B`. The frames did not
contain `127.0.0.1` or `:50051`. The log line was
`oip forward stream capability=thinking target=127.0.0.1:50051`.
`ModelReady` for `thinking` and `instruct` was true.
