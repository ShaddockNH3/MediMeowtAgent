from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from typing import Any

import grpc

from app.config import AI_GRPC_TARGET
from app.grpc_gen import medical_ai_pb2 as pb2
from app.grpc_gen import medical_ai_pb2_grpc as pb2_grpc


class AIGrpcClient:
    """与 ai-service 通信的强类型 gRPC 客户端（复用线程安全 Channel + 透传 v3 动态轮次字段）。"""

    def __init__(self, target: str = AI_GRPC_TARGET) -> None:
        self.target = target
        self._lock = threading.Lock()
        self._channel: grpc.Channel | None = None

    def _get_channel(self) -> grpc.Channel:
        if self._channel is None:
            with self._lock:
                if self._channel is None:
                    self._channel = grpc.insecure_channel(
                        self.target,
                        options=[
                            ("grpc.max_receive_message_length", 16 * 1024 * 1024),
                            ("grpc.max_send_message_length", 16 * 1024 * 1024),
                        ],
                    )
        return self._channel

    def close(self) -> None:
        with self._lock:
            if self._channel is not None:
                self._channel.close()
                self._channel = None

    def _build_request(
        self,
        *,
        request_id: str,
        session_id: str,
        selected_department: str,
        patient_text: str,
        attachments: list[dict[str, Any]],
        prior_state: dict[str, Any] | None,
        followup_round: int,
        max_followup_rounds: int = 0,
        complexity_tier: str = "",
        reopen_turn: bool = False,
        switch_department_from: str = "",
        provider_override: dict[str, Any] | None = None,
    ) -> pb2.IntakeRequest:
        proto_atts = [
            pb2.Attachment(
                id=a["ev_id"],
                filename=a["filename"],
                kind=a["kind"],
                mime_type=a["mime_type"],
                content=a["content"],
            )
            for a in attachments
        ]
        prov = None
        if provider_override:
            prov = pb2.ProviderOverride(
                provider_id=str(provider_override.get("provider_id", "")),
                base_url=str(provider_override.get("base_url", "")),
                api_key=str(provider_override.get("api_key", "")),
                model=str(provider_override.get("model", "")),
                redact_pii=bool(provider_override.get("redact_pii", True)),
            )
        return pb2.IntakeRequest(
            request_id=request_id,
            session_id=session_id,
            selected_department=selected_department,
            patient_text=patient_text,
            attachments=proto_atts,
            state_json=json.dumps(prior_state or {}, ensure_ascii=False),
            followup_round=followup_round,
            max_followup_rounds=max_followup_rounds,
            complexity_tier=complexity_tier,
            reopen_turn=reopen_turn,
            switch_department_from=switch_department_from,
            provider=prov,
        )

    def stream_intake(self, **kwargs: Any) -> Iterator[dict[str, Any]]:
        req = self._build_request(**kwargs)
        stub = pb2_grpc.MedicalIntakeServiceStub(self._get_channel())
        for evt in stub.RunIntakeStream(req, timeout=90):
            yield {
                "event_type": evt.event_type,
                "node": evt.node,
                "status": evt.status,
                "elapsed_ms": evt.elapsed_ms,
                "payload": json.loads(evt.payload_json) if evt.payload_json else {},
            }

    def test_provider(self, provider: dict[str, Any]) -> dict[str, Any]:
        try:
            stub = pb2_grpc.MedicalIntakeServiceStub(self._get_channel())
            resp = stub.TestProvider(
                pb2.ProviderTestRequest(
                    provider=pb2.ProviderOverride(
                        provider_id=str(provider.get("provider_id", "custom")),
                        base_url=str(provider.get("base_url", "")),
                        api_key=str(provider.get("api_key", "")),
                        model=str(provider.get("model", "")),
                        redact_pii=bool(provider.get("redact_pii", True)),
                    )
                ),
                timeout=35,
            )
            return {"ok": resp.ok, "latency_ms": resp.latency_ms, "model": resp.model, "message": resp.message}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "latency_ms": 0, "model": str(provider.get("model", "")), "message": f"gRPC 不可达: {type(exc).__name__}"}

    def health(self) -> dict[str, Any]:
        try:
            stub = pb2_grpc.MedicalIntakeServiceStub(self._get_channel())
            resp = stub.HealthCheck(pb2.HealthEmpty(), timeout=3)
            return {
                "ok": resp.ok,
                "version": resp.version,
                "loaded_skills": list(resp.loaded_skills),
                "providers": list(resp.providers),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": type(exc).__name__}
