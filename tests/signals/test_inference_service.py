"""zndx.inference.v1.Inference is served beside Engine and is discoverable."""

from __future__ import annotations

import grpc

from signals.engine.generated.zndx.inference.v1 import inference_pb2
from signals.engine.server import reflected_service_names
from signals.engine.servicers.inference import InferenceServicer


class _Abort(Exception):
    def __init__(self, code, details):
        self.code = code
        self.details = details


class _Context:
    def abort(self, code, details):
        raise _Abort(code, details)


def test_inference_is_a_reflected_signals_service() -> None:
    assert "zndx.inference.v1.Inference" in reflected_service_names()


def test_hub_answers_liveness_and_refuses_to_invent_a_model() -> None:
    svc = InferenceServicer()
    ctx = _Context()
    assert svc.ServerLive(inference_pb2.ServerLiveRequest(), ctx).live
    assert svc.ServerReady(inference_pb2.ServerReadyRequest(), ctx).ready
    ready = svc.ModelReady(inference_pb2.ModelReadyRequest(name="thinking"), ctx)
    assert ready.ready is False
    meta = svc.ServerMetadata(inference_pb2.ServerMetadataRequest(), ctx)
    assert meta.name == "signals"
    assert "model_stream_infer" in meta.extensions
    try:
        svc.ModelInfer(inference_pb2.ModelInferRequest(model_name="thinking"), ctx)
    except _Abort as exc:
        assert exc.code == grpc.StatusCode.FAILED_PRECONDITION
    else:
        raise AssertionError("ModelInfer was accepted")
