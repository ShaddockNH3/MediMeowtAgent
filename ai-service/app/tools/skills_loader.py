from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.tools.red_flags import _keyword_present_positive

_DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"


@dataclass(slots=True)
class DepartmentSkill:
    department: str
    slug: str
    aliases: list[str]
    colloquial_aliases: list[str]
    required_slots: list[str]
    critical_slots: list[str]
    pertinent_negatives: list[str]
    high_miss_items: list[str]
    followup_focus: list[str]
    path: str
    body: str
    meta: dict[str, object] = field(default_factory=dict)


def _parse_frontmatter(raw: str) -> tuple[dict[str, object], str]:
    if not raw.startswith("---"):
        return {}, raw.strip()
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}, raw.strip()
    meta = yaml.safe_load(parts[1]) or {}
    return meta, parts[2].strip()


class SkillRegistry:
    """按需加载科室 SKILL.md（6+6+1 体系，含口语别名、关键阴性症状、漏说项与通用兜底）。"""

    def __init__(self, skills_dir: Path | None = None) -> None:
        self.skills_dir = skills_dir or _DEFAULT_SKILLS_DIR
        self._skills: dict[str, DepartmentSkill] = {}
        self.reload()

    def reload(self) -> None:
        self._skills.clear()
        if not self.skills_dir.exists():
            return
        for md_path in sorted(self.skills_dir.glob("*/SKILL.md")):
            raw = md_path.read_text(encoding="utf-8")
            meta, body = _parse_frontmatter(raw)
            dept = str(meta.get("department") or md_path.parent.name)
            slug = str(meta.get("slug") or md_path.parent.name)
            aliases = [str(a) for a in (meta.get("aliases") or [])]
            colloquial = [str(a) for a in (meta.get("colloquial_aliases") or [])]
            slots = [str(s) for s in (meta.get("required_slots") or [])]
            critical = [str(s) for s in (meta.get("critical_slots") or [])] or slots[:3]
            negs = [str(s) for s in (meta.get("pertinent_negatives") or [])]
            high_miss = [str(s) for s in (meta.get("high_miss_items") or [])]
            fu = [str(s) for s in (meta.get("followup_focus") or [])]
            self._skills[dept] = DepartmentSkill(
                department=dept,
                slug=slug,
                aliases=aliases,
                colloquial_aliases=colloquial,
                required_slots=slots,
                critical_slots=critical,
                pertinent_negatives=negs,
                high_miss_items=high_miss,
                followup_focus=fu,
                path=f"skills/{md_path.parent.name}/SKILL.md",
                body=body,
                meta=meta,
            )

    def list_departments(self, include_general: bool = False) -> list[str]:
        if include_general:
            return list(self._skills.keys())
        return [d for d, s in self._skills.items() if s.slug != "general"]

    def get_general(self) -> DepartmentSkill | None:
        for s in self._skills.values():
            if s.slug == "general":
                return s
        return None

    def get(self, department: str) -> DepartmentSkill | None:
        if department in self._skills:
            return self._skills[department]
        normalized = department.strip()
        if not normalized:
            return None
        for skill in self._skills.values():
            if skill.slug == "general":
                continue
            if normalized in skill.department or skill.department in normalized:
                return skill
            if any(alias in normalized for alias in skill.aliases):
                return skill
        return None

    def match_from_text(self, text: str) -> DepartmentSkill | None:
        """从纯主诉/症状文本匹配最佳科室（跳过 general 与仅含过敏/既往背景的误导词）。"""
        best: tuple[int, DepartmentSkill] | None = None
        for skill in self._skills.values():
            if skill.slug == "general":
                continue
            score = 0
            if _keyword_present_positive(text, skill.department):
                score += 4
            for alias in skill.aliases:
                if _keyword_present_positive(text, alias):
                    score += 2
            for cq in skill.colloquial_aliases:
                if _keyword_present_positive(text, cq):
                    score += 2
            if score > 0 and (best is None or score > best[0]):
                best = (score, skill)
        return best[1] if best else None
