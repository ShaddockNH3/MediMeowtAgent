from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from app.gateway.redact import redact_pii
from app.schemas.intake import IntakeTurnResult

_DEFAULT_TRACE_PATH = Path(__file__).resolve().parent.parent.parent / "runtime" / "traces.jsonl"
_DEFAULT_SAMPLE_PATH = Path(__file__).resolve().parent.parent.parent / "runtime" / "guard_samples.jsonl"


class TraceRecorder:
    """记录每次预问诊运行的 JSONL 轨迹，用于回放、排障、评测与可选脱敏微调样本采样。"""

    def __init__(
        self,
        trace_path: Path | None = None,
        sample_path: Path | None = None,
    ) -> None:
        self.trace_path = trace_path or _DEFAULT_TRACE_PATH
        self.sample_path = sample_path or _DEFAULT_SAMPLE_PATH

    def record(self, request_id: str, session_id: str, result: IntakeTurnResult) -> None:
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "request_id": request_id,
            "session_id": session_id,
            "status": result.status,
            "triage_level": result.triage_level,
            "selected_department": result.selected_department,
            "suggested_department": result.suggested_department,
            "department_match": result.department_match,
            "provider_used": result.provider_used,
            "model_used": result.model_used,
            "redacted_count": result.redacted_count,
            "needs_manual_review": result.needs_manual_review,
            "verification_passed": result.verification.passed,
            "trace": [t.model_dump() for t in result.trace],
        }
        with self.trace_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

        if os.getenv("TRACE_SAMPLE_REDACTED", "0").strip() == "1":
            self._record_redacted_sample(request_id, session_id, result)

    def _record_redacted_sample(self, request_id: str, session_id: str, result: IntakeTurnResult) -> None:
        """仅落盘 PII 脱敏后的文本与弱标签元数据，供后续人工复核与微调数据集构建。"""
        raw_parts = [
            e.content.strip()
            for e in result.evidences
            if e.kind in {"patient_text", "followup_answer", "questionnaire"} and e.content.strip()
        ]
        if not raw_parts:
            return
        masked_text, extra_redacted = redact_pii("；".join(raw_parts))
        self.sample_path.parent.mkdir(parents=True, exist_ok=True)
        sample = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "request_id": request_id,
            "session_id": session_id,
            "selected_department": result.selected_department,
            "patient_text_redacted": masked_text,
            "redacted_count": result.redacted_count + extra_redacted,
            "weak_label": {
                "triage_level": result.triage_level,
                "red_flag_ids": [h.rule_id for h in result.red_flags],
                "suggested_department": result.suggested_department,
                "department_match": result.department_match,
                "verification_passed": result.verification.passed,
                "needs_manual_review": result.needs_manual_review,
                "status": result.status,
            },
            "provider_used": result.provider_used,
            "model_used": result.model_used,
            "reviewed": False,
        }
        with self.sample_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(sample, ensure_ascii=False) + "\n")
