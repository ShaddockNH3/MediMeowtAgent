from __future__ import annotations

import json
from typing import Any

from app.gateway.router import LLMGateway, ProviderConfig


class FactUnitPatientSimulator:
    """借鉴 Google AMIE / Baichuan-M2 的防泄题患者模拟器。

    - 首轮仅释放模糊主诉（chief_complaint）
    - 后续仅在 Agent 问题命中某个 Fact Unit 关键词（或 LLM 判定已问到）时才如实披露
    - 可选在第 trigger_turn 轮释放 delayed_red_flag 以压测多轮中途急危中断能力
    """

    def __init__(
        self,
        case: dict[str, Any],
        *,
        mode: str = "deterministic",
        gateway: LLMGateway | None = None,
        sim_provider: ProviderConfig | None = None,
    ) -> None:
        self.case = case
        self.mode = mode
        self.gateway = gateway
        self.sim_provider = sim_provider
        self.disclosed_indices: set[int] = set()
        self.red_flag_emitted = False

    def opening_message(self) -> str:
        return str(self.case.get("chief_complaint") or "").strip()

    def reply(self, *, turn_idx: int, assistant_message: str, followup_questions: list[dict[str, Any]]) -> str:
        drf = self.case.get("delayed_red_flag")
        if isinstance(drf, dict) and not self.red_flag_emitted and turn_idx >= int(drf.get("trigger_turn", 2)):
            self.red_flag_emitted = True
            return str(drf.get("text") or "").strip()

        q_blob = assistant_message + " " + " ".join(f"{q.get('slot', '')} {q.get('question', '')}" for q in followup_questions)
        facts = self.case.get("hidden_facts") or []

        if self.mode == "llm" and self.gateway is not None and self.sim_provider is not None:
            return self._reply_llm(q_blob, facts)
        return self._reply_deterministic(q_blob, facts)

    def _reply_deterministic(self, q_blob: str, facts: list[dict[str, Any]]) -> str:
        revealed: list[str] = []
        for idx, f in enumerate(facts):
            if idx in self.disclosed_indices:
                continue
            kws = [str(k) for k in (f.get("keywords") or []) if k]
            slot = str(f.get("slot") or "")
            if (slot and slot in q_blob) or any(kw in q_blob for kw in kws):
                self.disclosed_indices.add(idx)
                revealed.append(f"{slot}：{f.get('fact', '')}" if slot else str(f.get("fact", "")))
        if revealed:
            return "；".join(revealed)
        # 检查是否问到阴性症状
        negs = self.case.get("pertinent_negatives") or []
        if negs and any(w in q_blob for w in ("无", "没有", "是否", "有没有", "伴随")):
            return f"没有其他特别不适（{negs[0]}）"
        return "这个我不太确定，没太注意。"

    def _reply_llm(self, q_blob: str, facts: list[dict[str, Any]]) -> str:
        undisclosed = [f for i, f in enumerate(facts) if i not in self.disclosed_indices]
        if not undisclosed:
            return "其他的我就不知道了，没太注意。"
        sys_p = (
            f"你正在扮演一位真实门诊患者，表达风格：{self.case.get('persona', '普通口语')}。"
            "严格防泄题规则：只能回答医生明确问到的信息，严禁主动把没问到的信息一次说完；"
            "如果医生问的问题不在下方待披露事实中，回答“这个不太确定/没注意”。请用1~2句自然口语回复。"
        )
        usr_p = (
            f"主诉：{self.case.get('chief_complaint')}\n"
            f"待披露事实（含索引）：{json.dumps(list(enumerate(undisclosed)), ensure_ascii=False)}\n"
            f"医生本轮提问：{q_blob}\n"
            "请返回 JSON：{\"reply\": \"...\", \"disclosed_fact_texts\": [\"...\"]}"
        )
        try:
            res = self.gateway.chat(  # type: ignore[union-attr]
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                json_mode=True, temperature=0.2, override=self.sim_provider,
            )
            obj = json.loads(res.content)
            for txt in obj.get("disclosed_fact_texts") or []:
                for idx, f in enumerate(facts):
                    if str(f.get("fact", "")) in str(txt) or str(txt) in str(f.get("fact", "")):
                        self.disclosed_indices.add(idx)
            return str(obj.get("reply") or "这个不太确定。")
        except Exception:  # noqa: BLE001
            return self._reply_deterministic(q_blob, facts)

    def recall_stats(self) -> dict[str, Any]:
        facts = self.case.get("hidden_facts") or []
        crit_total = sum(1 for f in facts if f.get("critical"))
        crit_hit = sum(1 for i, f in enumerate(facts) if f.get("critical") and i in self.disclosed_indices)
        return {
            "total_facts": len(facts),
            "disclosed_facts": len(self.disclosed_indices),
            "fact_recall": round(len(self.disclosed_indices) / max(1, len(facts)), 4),
            "critical_total": crit_total,
            "critical_hit": crit_hit,
            "critical_recall": round(crit_hit / max(1, crit_total), 4) if crit_total else 1.0,
        }
