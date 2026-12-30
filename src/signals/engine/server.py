"""Multi-service gRPC server: Engine, Scheduler, and Inference."""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent import futures
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import grpc
from grpc_reflection.v1alpha import reflection

from typing import Callable

from signals.engine.activities import ActivityError, ActivityService, LeaseStore, scheduled_declare_http
from signals.engine.config import EngineConfig
from signals.engine.generated.zndx.engine.v1 import engine_pb2, engine_pb2_grpc
from signals.engine.generated.zndx.scheduler.v1 import scheduler_pb2, scheduler_pb2_grpc
from signals.engine.projection import ProjectionStore
from signals.engine.generated.zndx.inference.v1 import inference_pb2, inference_pb2_grpc
from signals.engine.inference_route import OIP_MAX_MESSAGE_BYTES, grpc_message_options
from signals.engine.peer_directory import PeerDirectory
from signals.engine.servicers.engine_status import SignalsEngineServicer
from signals.engine.servicers.inference import InferenceServicer
from signals.engine.servicers.scheduler import SchedulerServicer
from signals.engine.workloads import WorkloadTable
from signals.engine.yk_client import YkRestClient

log = logging.getLogger("signals.engine.server")


def _start_control_http(
    cfg: EngineConfig,
    table: WorkloadTable,
    leases: LeaseStore | None = None,
    activities: Callable[[], ActivityService] | None = None,
) -> ThreadingHTTPServer:
    """Loopback attach/list for the lab proof process (not C2, not lattice) and
    the coordination LEASE view the Airflow ``SignalsActivitySensor`` observes
    (``GET /coord/activities[/<activity_id>]``; bridged into the cluster as
    ``signals-engine-control`` — Signals-internal topology, never a peer's).
    ``POST /coord/activities`` lets a scheduled Airflow run declare ITSELF as an
    activity (its ``declare`` task, SignalsDeclareOperator) — the run IS the
    activity; the claims it carries are its workload's queue configuration."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            log.info("control: " + fmt, *args)

        def _json(self, code: int, body: dict) -> None:
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in ("/healthz", "/"):
                self._json(200, {"ok": True, "service": "signals-engine-control"})
                return
            if path == "/workloads":
                rows = [
                    {"workload_id": r.workload_id, "pid": r.pid}
                    for r in table.list()
                ]
                self._json(200, {"workloads": rows})
                return
            if path.startswith("/coord/activities"):
                if leases is None:
                    self._json(503, {"error": "lease store not configured"})
                    return
                now_ns = time.time_ns()
                rest = path[len("/coord/activities"):].strip("/")
                try:
                    if not rest:
                        self._json(200, {"activities": leases.alive(now_ns), "now_ns": now_ns})
                    else:
                        view = leases.view(rest, now_ns)
                        self._json(200 if view.get("state") != "unknown" else 404, view)
                except ActivityError as e:
                    self._json(400, {"error": str(e)})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode() or "{}")
            except json.JSONDecodeError:
                self._json(400, {"error": "invalid json"})
                return
            if path == "/workloads":
                wid = str(payload.get("workload_id") or "")
                try:
                    row = table.attach(wid)
                except ValueError as e:
                    self._json(400, {"error": str(e)})
                    return
                self._json(
                    200,
                    {"workload_id": row.workload_id, "pid": row.pid},
                )
                return
            if path.rstrip("/") == "/coord/activities":
                if activities is None:
                    self._json(503, {"error": "activity service not configured"})
                    return
                code, body = scheduled_declare_http(activities(), payload)
                self._json(code, body)
                return
            self._json(404, {"error": "not found"})

    try:
        httpd = ThreadingHTTPServer((cfg.control_host, cfg.control_port), Handler)
    except OSError as e:
        # A restart race can leave the prior control socket briefly held. The
        # lattice Engine + Scheduler serving does not depend on this control HTTP,
        # so a bind failure must not crash or degrade the engine — log and skip.
        log.warning(
            "engine control HTTP bind on %s failed (%s) — continuing without it",
            cfg.control_addr, e,
        )
        return None
    threading.Thread(target=httpd.serve_forever, name="engine-control", daemon=True).start()
    log.info(
        "engine control HTTP on %s (POST /workloads; GET /coord/activities[/<id>] leases=%s; "
        "POST /coord/activities schedule-declared=%s)",
        cfg.control_addr, leases.root if leases is not None else "off", "on" if activities else "off",
    )
    return httpd


def _start_telemetry_http() -> None:
    """LAN pull of live DCGM as OTLP. No retain. 503 if exporter is down."""
    import os

    from signals.telemetry.dcgm_otel import serve as otel_serve

    host = os.environ.get("SIGNALS_DCGM_OTEL_HOST", "0.0.0.0")
    port = int(os.environ.get("SIGNALS_DCGM_OTEL_PORT", "9410"))
    httpd = otel_serve(host, port)
    threading.Thread(target=httpd.serve_forever, name="dcgm-otel", daemon=True).start()
    log.info("dcgm otel pull on %s:%s GET /v1/metrics (no store)", host, port)
    return httpd


def reflected_service_names() -> tuple[str, ...]:
    """Services a signals-protocol client can discover on this server."""
    return (
        engine_pb2.DESCRIPTOR.services_by_name["Engine"].full_name,
        scheduler_pb2.DESCRIPTOR.services_by_name["Scheduler"].full_name,
        inference_pb2.DESCRIPTOR.services_by_name["Inference"].full_name,
        reflection.SERVICE_NAME,
    )


def serve(cfg: EngineConfig | None = None) -> None:
    cfg = cfg or EngineConfig.from_env()
    yk = YkRestClient(cfg.yk_rest_url, timeout_s=cfg.yk_request_timeout_s)
    store = ProjectionStore(cfg.projection_root)
    workloads = WorkloadTable()
    # One lease store for both faces: the Scheduler RPCs write it, the control
    # HTTP serves it to the Airflow sensor's trigger.
    leases = LeaseStore(store.root / "activities")
    scheduler = SchedulerServicer(yk, store, apply_cfg=cfg.apply, leases=leases)
    # The control HTTP's POST /coord/activities declares through the SAME
    # ActivityService the Scheduler RPCs use (one lease store, one arbiter).
    _start_control_http(cfg, workloads, leases, scheduler.activities)
    _start_telemetry_http()

    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=16),
        options=grpc_message_options(),
    )
    directory = PeerDirectory(cfg.project)
    engine_pb2_grpc.add_EngineServicer_to_server(
        SignalsEngineServicer(cfg.project, yk, workloads=workloads, peers=directory),
        server,
    )
    scheduler_pb2_grpc.add_SchedulerServicer_to_server(scheduler, server)
    inference_pb2_grpc.add_InferenceServicer_to_server(
        InferenceServicer(directory=directory, listen=cfg.listen_addr),
        server,
    )

    SERVICE_NAMES = reflected_service_names()
    reflection.enable_server_reflection(SERVICE_NAMES, server)

    addr = cfg.listen_addr
    server.add_insecure_port(addr)
    server.start()
    log.info(
        "signals-engine listening on %s (Engine + Scheduler + Inference + reflection); "
        "backend=%s projection=%s oip_max_message_bytes=%s",
        addr,
        cfg.yk_rest_url,
        cfg.projection_root,
        OIP_MAX_MESSAGE_BYTES,
    )
    server.wait_for_termination()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    serve()


if __name__ == "__main__":
    main()
