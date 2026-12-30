"""zndx.inference.v1.Inference forwards to the peer that hosts the capability."""

from __future__ import annotations

import inspect
import json

import grpc

from signals.engine.generated.zndx.engine.v1 import engine_pb2
from signals.engine.generated.zndx.inference.v1 import inference_pb2
from signals.engine.inference_route import (
    GURU_NOHOST,
    OIP_MAX_MESSAGE_BYTES,
    grpc_message_options,
    hosts_capability,
    inference_seeds,
    local_contract_targets,
    routing_frame,
)
from signals.engine.server import reflected_service_names
from signals.engine.servicers.inference import InferenceServicer


class _Abort(Exception):
    def __init__(self, code, details):
        self.code = code
        self.details = details


class _Context:
    def abort(self, code, details):
        raise _Abort(code, details)


class _Rpc(grpc.RpcError):
    def __init__(self, code):
        super().__init__(code.name)
        self._code = code

    def code(self):
        return self._code

    def details(self):
        return self._code.name


class _Directory:
    def __init__(self, rows):
        self._rows = rows

    def live(self):
        return list(self._rows)


def _status(*caps: str) -> engine_pb2.StatusResponse:
    return engine_pb2.StatusResponse(
        project="gaius",
        endpoints=[
            engine_pb2.Endpoint(capability=cap, model="Qwen/Qwen3.8-27B", healthy=True)
            for cap in caps
        ],
    )


def _frame(name: str, text: str) -> inference_pb2.ModelInferResponse:
    response = inference_pb2.ModelInferResponse(model_name="thinking", id="req-1")
    tensor = response.outputs.add()
    tensor.name = name
    tensor.datatype = "BYTES"
    tensor.shape.append(1)
    tensor.contents.bytes_contents.append(text.encode())
    return response


class _Peer:
    def __init__(self, status, *, ready=True, frames=None, stream_error=None):
        self._status = status
        self._ready = ready
        self._frames = list(frames or [])
        self._stream_error = stream_error
        self.closed = False
        self.saw = None

    def status(self):
        return self._status

    def model_ready(self, name):
        return self._ready

    def model_metadata(self, request):
        return inference_pb2.ModelMetadataResponse(name=request.name, platform="vllm")

    def model_infer(self, request):
        return _frame("completion", "pong")

    def model_stream(self, requests, metadata=None):
        if self._stream_error is not None:
            raise self._stream_error
        self.metadata = metadata
        self.saw = next(requests)
        return iter(self._frames)

    def close(self):
        self.closed = True


def test_inference_is_a_reflected_signals_service() -> None:
    assert "zndx.inference.v1.Inference" in reflected_service_names()


def test_hub_without_a_peer_refuses_to_invent_a_model() -> None:
    svc = InferenceServicer(seeds=[])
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
        assert GURU_NOHOST in exc.details
        assert "asked none" in exc.details
    else:
        raise AssertionError("ModelInfer was accepted")


def test_instruct_is_not_served_as_thinking() -> None:
    assert hosts_capability(_status("thinking"), "thinking")
    assert not hosts_capability(_status("thinking"), "instruct")


def test_a_model_id_matches_the_hosted_model() -> None:
    status = engine_pb2.StatusResponse(
        project="gaius",
        endpoints=[
            engine_pb2.Endpoint(
                capability="embed-5",
                model="mistralai/Mistral-Multimodal-Embed-1B",
                healthy=True,
            )
        ],
    )
    assert hosts_capability(status, "mistralai/Mistral-Multimodal-Embed-1B")
    assert not hosts_capability(status, "Qwen/Qwen3.8-27B")


def test_contract_keeps_an_announced_host_and_uses_loopback_for_the_rest(tmp_path) -> None:
    path = tmp_path / "peer-contract.json"
    path.write_text(
        json.dumps(
            {
                "engine_grpc_lattice": {
                    "gaius": 50051,
                    "aegir": 50151,
                    "service": "zndx.engine.v1.Engine",
                }
            }
        )
    )
    seeds = inference_seeds(
        _Directory(
            [
                ("gaius", "other.host.example:50051"),
                ("opslab", "iroh:abcdef01@warp.example:55592"),
            ]
        ),
        "0.0.0.0:50551",
        env_target="127.0.0.1:50551",
        contract_peers=local_contract_targets(path),
    )
    assert seeds == ["other.host.example:50051", "127.0.0.1:50151"]


def test_stream_copies_frames_and_does_not_hand_the_peer_to_the_caller() -> None:
    host = _frame("text_delta", "pong")
    opened: list[str] = []
    ready_peer: list[_Peer] = []

    def open_peer(target):
        opened.append(target)
        if target.endswith(":50151"):
            return _Peer(_status(), ready=False)
        peer = _Peer(_status("thinking"), frames=[host])
        ready_peer.append(peer)
        return peer

    svc = InferenceServicer(
        seeds=["aegir.example:50151", "other.host.example:50051"],
        open_peer=open_peer,
    )
    request = inference_pb2.ModelInferRequest(model_name="thinking", id="req-1")
    frames = list(svc.ModelStreamInfer(iter([request]), _Context()))
    assert opened == ["aegir.example:50151", "other.host.example:50051"]
    assert frames[0].outputs[0].name == "progress"
    progress = json.loads(frames[0].outputs[0].contents.bytes_contents[0])
    assert progress == {"phase": "routing", "detail": "thinking"}
    raw = frames[0].SerializeToString()
    assert b"other.host.example" not in raw
    assert b"50051" not in raw
    assert frames[1] is host
    assert frames[0].parameters["capability"].string_param == "thinking"
    header = ready_peer[0].metadata[0]
    assert header[0] == "traceparent"
    assert header[1].startswith("00-")


def test_a_down_peer_is_skipped_for_unary_infer() -> None:
    opened: list[str] = []

    class Down(_Peer):
        def status(self):
            raise _Rpc(grpc.StatusCode.UNAVAILABLE)

    def open_peer(target):
        opened.append(target)
        if target.startswith("down"):
            return Down(_status())
        return _Peer(_status("thinking"))

    svc = InferenceServicer(seeds=["down.example:50051", "other.host.example:50051"], open_peer=open_peer)
    response = svc.ModelInfer(
        inference_pb2.ModelInferRequest(model_name="thinking", id="req-1"),
        _Context(),
    )
    assert opened == ["down.example:50051", "other.host.example:50051"]
    assert response.outputs[0].name == "completion"


def test_stream_miss_tries_the_next_peer_before_any_frame() -> None:
    host = _frame("completion", "pong")
    opened: list[str] = []

    def open_peer(target):
        opened.append(target)
        if target.startswith("old"):
            return _Peer(
                _status("thinking"),
                stream_error=_Rpc(grpc.StatusCode.UNIMPLEMENTED),
            )
        return _Peer(_status("thinking"), frames=[host])

    svc = InferenceServicer(seeds=["old.example:50051", "other.host.example:50051"], open_peer=open_peer)
    frames = list(
        svc.ModelStreamInfer(
            iter([inference_pb2.ModelInferRequest(model_name="thinking", id="req-1")]),
            _Context(),
        )
    )
    assert opened == ["old.example:50051", "other.host.example:50051"]
    assert json.loads(frames[0].outputs[0].contents.bytes_contents[0])["phase"] == "routing"
    assert frames[1] is host


def test_routing_frame_names_the_capability_only() -> None:
    frame = routing_frame("instruct", "req-9")
    body = json.loads(frame.outputs[0].contents.bytes_contents[0])
    assert body == {"phase": "routing", "detail": "instruct"}
    assert "model" not in frame.parameters


def test_forwarder_source_does_not_name_the_other_inference_service() -> None:
    import signals.engine.inference_route as route
    import signals.engine.servicers.inference as servicer

    text = inspect.getsource(route) + inspect.getsource(servicer)
    assert "GRPCInferenceService" not in text


def test_oip_message_ceiling_holds_a_sixteen_png_window() -> None:
    """The default gRPC ceiling is 4 MiB. The first 16-PNG window was 4,471,045 bytes."""
    assert OIP_MAX_MESSAGE_BYTES == 100 * 1024 * 1024
    assert 4_471_045 < OIP_MAX_MESSAGE_BYTES
    options = dict(grpc_message_options())
    assert options["grpc.max_receive_message_length"] == OIP_MAX_MESSAGE_BYTES
    assert options["grpc.max_send_message_length"] == OIP_MAX_MESSAGE_BYTES
