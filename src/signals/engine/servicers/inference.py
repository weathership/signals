"""zndx.inference.v1.Inference on the signals engine.

This is the Open Inference Protocol service. The hub answers liveness and
metadata. It does not host a model, so readiness of a named model is false
and infer RPCs fail closed. A hosting engine is the one that fills tensors.
"""

from __future__ import annotations

import grpc

from signals.engine.generated.zndx.inference.v1 import inference_pb2, inference_pb2_grpc

NO_MODEL = (
    "zndx.inference.v1.Inference does not host a model on this engine; "
    "use Engine/Status endpoints"
)


class InferenceServicer(inference_pb2_grpc.InferenceServicer):
    def ServerLive(self, request, context):  # noqa: N802
        return inference_pb2.ServerLiveResponse(live=True)

    def ServerReady(self, request, context):  # noqa: N802
        return inference_pb2.ServerReadyResponse(ready=True)

    def ModelReady(self, request, context):  # noqa: N802
        return inference_pb2.ModelReadyResponse(ready=False)

    def ServerMetadata(self, request, context):  # noqa: N802
        return inference_pb2.ServerMetadataResponse(
            name="signals",
            version="zndx.inference.v1",
            extensions=["model_stream_infer"],
        )

    def ModelMetadata(self, request, context):  # noqa: N802
        context.abort(grpc.StatusCode.NOT_FOUND, NO_MODEL)

    def ModelInfer(self, request, context):  # noqa: N802
        context.abort(grpc.StatusCode.FAILED_PRECONDITION, NO_MODEL)

    def ModelStreamInfer(self, request_iterator, context):  # noqa: N802
        context.abort(grpc.StatusCode.FAILED_PRECONDITION, NO_MODEL)
        yield inference_pb2.ModelInferResponse()
