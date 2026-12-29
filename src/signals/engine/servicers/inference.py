"""zndx.inference.v1.Inference on the signals engine.

The hub does not host a model. A capability request is forwarded to the
one federation peer whose Engine/Status lists that capability healthy and
whose zndx.inference.v1 ModelReady agrees. Frames from that peer are
copied back onto this call, which is the Iroh stream the opslab engine
is reading. This engine does not dial the caller.
"""

from __future__ import annotations

import logging

import grpc

from signals.engine.generated.zndx.inference.v1 import inference_pb2, inference_pb2_grpc
from signals.engine.inference_route import (
    hosts_capability,
    inference_seeds,
    is_miss,
    no_host_message,
    open_grpc_peer,
    routing_frame,
)
from signals.engine.inference_span import ForwardTrace

log = logging.getLogger("signals.engine.inference")


class InferenceServicer(inference_pb2_grpc.InferenceServicer):
    def __init__(self, directory=None, listen: str = "0.0.0.0:50551", *, seeds=None, open_peer=None):
        self._directory = directory
        self._listen = listen
        self._seeds = seeds
        self._open_peer = open_peer or open_grpc_peer

    def _seed_list(self) -> list[str]:
        if self._seeds is not None:
            return list(self._seeds)
        return inference_seeds(self._directory, self._listen)

    def _ready_peer(self, capability: str, *, skip: set[str] | None = None):
        """Return (target, peer, asked). The caller closes a non-None peer."""
        asked: list[str] = []
        skipped = skip or set()
        for target in self._seed_list():
            if target in skipped:
                continue
            asked.append(target)
            peer = self._open_peer(target)
            try:
                status = peer.status()
                if not hosts_capability(status, capability) or not peer.model_ready(capability):
                    peer.close()
                    continue
            except grpc.RpcError as exc:
                peer.close()
                if is_miss(exc):
                    continue
                raise
            return target, peer, asked
        return "", None, asked

    def _refuse(self, context, capability: str, asked: list[str]) -> None:
        context.abort(grpc.StatusCode.FAILED_PRECONDITION, no_host_message(capability, asked))

    def ServerLive(self, request, context):  # noqa: N802
        return inference_pb2.ServerLiveResponse(live=True)

    def ServerReady(self, request, context):  # noqa: N802
        return inference_pb2.ServerReadyResponse(ready=True)

    def ModelReady(self, request, context):  # noqa: N802
        name = (request.name or "").strip()
        if not name:
            return inference_pb2.ModelReadyResponse(ready=False)
        _target, peer, _asked = self._ready_peer(name)
        if peer is None:
            return inference_pb2.ModelReadyResponse(ready=False)
        peer.close()
        return inference_pb2.ModelReadyResponse(ready=True)

    def ServerMetadata(self, request, context):  # noqa: N802
        return inference_pb2.ServerMetadataResponse(
            name="signals",
            version="zndx.inference.v1",
            extensions=["model_stream_infer"],
        )

    def ModelMetadata(self, request, context):  # noqa: N802
        name = (request.name or "").strip()
        _target, peer, asked = self._ready_peer(name)
        if peer is None:
            context.abort(grpc.StatusCode.NOT_FOUND, no_host_message(name, asked))
            return None
        try:
            return peer.model_metadata(request)
        finally:
            peer.close()

    def ModelInfer(self, request, context):  # noqa: N802
        name = (request.model_name or "").strip()
        target, peer, asked = self._ready_peer(name)
        if peer is None:
            self._refuse(context, name, asked)
            return None
        log.info("oip forward unary capability=%s target=%s", name, target)
        try:
            return peer.model_infer(request)
        except grpc.RpcError as exc:
            if is_miss(exc):
                self._refuse(context, name, asked)
            context.abort(exc.code(), exc.details() or str(exc))
        finally:
            peer.close()

    def ModelStreamInfer(self, request_iterator, context):  # noqa: N802
        try:
            first = next(request_iterator)
        except StopIteration:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, no_host_message("", []))
            return
        name = (first.model_name or "").strip()
        asked: list[str] = []
        tried: set[str] = set()
        while True:
            target, peer, newly = self._ready_peer(name, skip=tried)
            asked.extend(newly)
            if peer is None:
                self._refuse(context, name, asked)
                return
            tried.add(target)

            def requests():
                yield first
                yield from request_iterator

            log.info("oip forward stream capability=%s target=%s", name, target)
            trace = ForwardTrace(first, target)
            error = ""
            try:
                iterator = iter(peer.model_stream(requests(), metadata=trace.metadata()))
                upstream = next(iterator)
            except StopIteration:
                try:
                    yield routing_frame(name, first.id)
                finally:
                    peer.close()
                    trace.finish()
                return
            except grpc.RpcError as exc:
                peer.close()
                if is_miss(exc):
                    continue
                trace.finish(status="ERROR", message_text=exc.code().name)
                context.abort(exc.code(), exc.details() or str(exc))
                return
            try:
                yield routing_frame(name, first.id)
                trace.note(upstream)
                yield upstream
                for frame in iterator:
                    trace.note(frame)
                    yield frame
            except grpc.RpcError as exc:
                error = exc.code().name
                raise
            finally:
                peer.close()
                trace.finish(
                    status="ERROR" if error else "OK",
                    message_text=error,
                )
            return
