from __future__ import annotations

import json
import os
import queue
import threading
import time
from concurrent import futures
from pathlib import Path

import grpc
from dotenv import load_dotenv

from app.agent.graph import MedMindIntakeAgent, RawAttachment
from app.gateway.router import OpenAICompatibleGateway, ProviderConfig, load_guard_provider
from app.grpc_gen import medical_ai_pb2 as pb2
from app.grpc_gen import medical_ai_pb2_grpc as pb2_grpc
from app.schemas.intake import TraceEvent
from app.tools.skills_loader import SkillRegistry
from app.trace.recorder import TraceRecorder

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

_STATUS_MAP = {
    "NEED_FOLLOWUP": pb2.NEED_FOLLOWUP,
    "COMPLETED": pb2.COMPLETED,
    "RED_FLAG_ESCALATED": pb2.RED_FLAG_ESCALATED,
    "DEPARTMENT_MISMATCH": pb2.DEPARTMENT_MISMATCH,
    "DEGRADED_FALLBACK": pb2.DEGRADED_FALLBACK,
}


def _to_override(msg: pb2.ProviderOverride) -> ProviderConfig | None:
    if not msg or not (msg.base_url or msg.model or msg.provider_id):
        return None
    return ProviderConfig(
        provider_id=msg.provider_id or "custom",
        name=msg.provider_id or "自定义",
        base_url=msg.base_url,
        api_key=msg.api_key,
        model=msg.model,
        supports_vision=True,
        redact_pii=msg.redact_pii,
        enabled=True,
    )


def _to_attachments(req: pb2.IntakeRequest) -> list[RawAttachment]:
    out: list[RawAttachment] = []
    for a in req.attachments:
        if not a.content:
            continue
        out.append(
            {
                "id": a.id,
                "filename": a.filename or "upload.jpg",
                "kind": a.kind or "skin_photo",
                "mime_type": a.mime_type or "image/jpeg",
                "content": bytes(a.content),
            }
        )
    return out


class MedicalIntakeServicer(pb2_grpc.MedicalIntakeServiceServicer):
    def __init__(self) -> None:
        self.gateway = OpenAICompatibleGateway()
        self.guard_provider = load_guard_provider()
        self.skills = SkillRegistry()
        self.agent = MedMindIntakeAgent(
            gateway=self.gateway,
            skills=self.skills,
            guard_provider=self.guard_provider,
        )
        self.recorder = TraceRecorder()

    def RunIntakeSync(self, request: pb2.IntakeRequest, context: grpc.ServicerContext) -> pb2.IntakeResponse:
        try:
            prior = json.loads(request.state_json) if request.state_json else None
            result, persisted = self.agent.run(
                request_id=request.request_id or f"req_{int(time.time()*1000)}",
                session_id=request.session_id or "anon",
                selected_department=request.selected_department,
                patient_text=request.patient_text,
                attachments=_to_attachments(request),
                prior_state=prior,
                followup_round=request.followup_round,
                max_followup_rounds=request.max_followup_rounds or None,
                complexity_tier=request.complexity_tier,
                reopen_turn=request.reopen_turn,
                switch_department_from=request.switch_department_from,
                override_provider=_to_override(request.provider),
            )
            self.recorder.record(request.request_id, request.session_id, result)
            return pb2.IntakeResponse(
                request_id=request.request_id,
                session_id=request.session_id,
                status=_STATUS_MAP.get(result.status, pb2.COMPLETED),
                triage_level=result.triage_level,
                triage_sublevel=result.triage_sublevel,
                complexity_tier=result.complexity_tier,
                adaptive_max_rounds=result.adaptive_max_rounds,
                slot_coverage_ratio=result.slot_coverage_ratio,
                selected_department=result.selected_department,
                suggested_department=result.suggested_department,
                state_json=json.dumps(persisted, ensure_ascii=False),
                result_json=result.model_dump_json(),
            )
        except Exception as exc:  # noqa: BLE001
            return pb2.IntakeResponse(
                request_id=request.request_id,
                session_id=request.session_id,
                status=pb2.ERROR,
                triage_level="GREEN",
                error_message=f"{type(exc).__name__}: {str(exc)[:200]}",
            )

    def RunIntakeStream(self, request: pb2.IntakeRequest, context: grpc.ServicerContext):
        q: queue.Queue[pb2.IntakeEvent | None] = queue.Queue()

        def on_event(evt: TraceEvent) -> None:
            q.put(
                pb2.IntakeEvent(
                    event_type="trace",
                    node=evt.node,
                    status=evt.status,
                    elapsed_ms=evt.elapsed_ms,
                    payload_json=evt.model_dump_json(),
                )
            )

        def worker() -> None:
            try:
                prior = json.loads(request.state_json) if request.state_json else None
                result, persisted = self.agent.run(
                    request_id=request.request_id or f"req_{int(time.time()*1000)}",
                    session_id=request.session_id or "anon",
                    selected_department=request.selected_department,
                    patient_text=request.patient_text,
                    attachments=_to_attachments(request),
                    prior_state=prior,
                    followup_round=request.followup_round,
                    max_followup_rounds=request.max_followup_rounds or None,
                    complexity_tier=request.complexity_tier,
                    reopen_turn=request.reopen_turn,
                    switch_department_from=request.switch_department_from,
                    override_provider=_to_override(request.provider),
                    event_cb=on_event,
                )
                self.recorder.record(request.request_id, request.session_id, result)
                q.put(
                    pb2.IntakeEvent(
                        event_type="result",
                        node="done",
                        status=result.status,
                        payload_json=json.dumps(
                            {
                                "state": persisted,
                                "result": result.model_dump(),
                            },
                            ensure_ascii=False,
                        ),
                    )
                )
            except Exception as exc:  # noqa: BLE001
                q.put(
                    pb2.IntakeEvent(
                        event_type="error",
                        node="server",
                        status="ERROR",
                        payload_json=json.dumps({"error": f"{type(exc).__name__}: {str(exc)[:200]}"}, ensure_ascii=False),
                    )
                )
            finally:
                q.put(None)

        threading.Thread(target=worker, daemon=True).start()
        while True:
            item = q.get()
            if item is None:
                break
            yield item

    def TestProvider(self, request: pb2.ProviderTestRequest, context: grpc.ServicerContext) -> pb2.ProviderTestResponse:
        cfg = _to_override(request.provider)
        if cfg is None:
            return pb2.ProviderTestResponse(ok=False, latency_ms=0, message="缺少服务商参数")
        if cfg.provider_id == "guard":
            from app.tools.guard import run_guard_classify

            guard_cfg = ProviderConfig(
                provider_id="guard",
                name="前置分诊守卫（MediGuard-Mini）",
                base_url=cfg.base_url,
                api_key=cfg.api_key or "EMPTY",
                model=cfg.model or "ShaddockNH3/mediguard-mini-4b-grpo",
                supports_vision=False,
                redact_pii=cfg.redact_pii,
                enabled=True,
                timeout_s=5.0,
                allow_failover=False,
                max_tokens=256,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )
            dec, latency_ms, err = run_guard_classify(
                self.gateway,
                guard_cfg,
                patient_text="咽喉痛三天，没有胸闷心慌。",
                selected_department="心内科",
                department_options=self.skills.list_departments(),
            )
            if dec is None:
                return pb2.ProviderTestResponse(ok=False, latency_ms=latency_ms, model=guard_cfg.model, message=f"契约探针失败：{err or 'invalid_json'}")
            return pb2.ProviderTestResponse(
                ok=True,
                latency_ms=latency_ms,
                model=guard_cfg.model,
                message=f"契约校验通过：triage={dec.triage_level}, suggested={dec.suggested_department}, match={dec.department_match}",
            )
        if not cfg.api_key:
            for p in self.gateway.providers:
                if p.provider_id == cfg.provider_id and p.api_key:
                    cfg.api_key = p.api_key
                    break
        ok, latency_ms, msg = self.gateway.test_provider(cfg)
        return pb2.ProviderTestResponse(ok=ok, latency_ms=latency_ms, model=cfg.model, message=msg)

    def HealthCheck(self, request: pb2.HealthEmpty, context: grpc.ServicerContext) -> pb2.HealthResponse:
        return pb2.HealthResponse(
            ok=True,
            version="3.0.0",
            loaded_skills=self.skills.list_departments(),
            providers=self.gateway.list_provider_ids(),
        )


def serve() -> None:
    host = os.getenv("AI_GRPC_HOST", "127.0.0.1")
    port = os.getenv("AI_GRPC_PORT", "50051")
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    pb2_grpc.add_MedicalIntakeServiceServicer_to_server(MedicalIntakeServicer(), server)
    server.add_insecure_port(f"{host}:{port}")
    server.start()
    print(f"MedMind ai-service gRPC listening on {host}:{port}")
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        server.stop(0)


if __name__ == "__main__":
    serve()
