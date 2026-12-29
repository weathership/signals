# zndx.inference.v1.Inference is on the engine

The KServe Open Inference Protocol gRPC service is now
`zndx.inference.v1.Inference`, same RPCs and message field numbers, plus
`ModelStreamInfer`. Reflection on `127.0.0.1:50551` lists it beside Engine
and Scheduler. The hub answers ServerLive. It does not host a model, so
ModelInfer fails closed.
