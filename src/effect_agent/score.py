"""Chấm điểm 'Dynamic Component' 0-100 cho mỗi component + cả file.

5 khía cạnh:
  effect-health (30)  — deps đầy đủ, cleanup, không async-effect, effect ngắn
  purity      (20)    — render không side effect
  prop-driven (25)    — nhận props, dùng props, không hardcode
  contract    (15)    — props có type (TSX) + giá trị mặc định
  reusability (10)    — export + memo
"""

from __future__ import annotations

from dataclasses import dataclass, field as dc_field

from .parser import find, walk
from .nodes import Component, find_hardcoded
from .rules import Issue

VERDICTS = [
    (85, "✅ Dynamic component chuẩn — tái sử dụng được ngay"),
    (60, "⚠️ Gần đạt — cần chỉnh sửa vài điểm"),
    (0,  "❌ Chưa dynamic — cần refactor đáng kể"),
]


@dataclass
class PartScore:
    name: str
    got: int
    max: int
    note: str


@dataclass
class Score:
    total: int
    verdict: str
    parts: list[PartScore] = dc_field(default_factory=list)

    @property
    def verdict_emoji(self) -> str:
        return self.verdict.split(" ", 1)[0]


def _count(issues: list[Issue], rule: str) -> int:
    return sum(1 for i in issues if i.rule == rule)


def _props_used(sf, comp: Component) -> bool:
    names = list(comp.prop_names)
    if comp.simple_param:
        names.append(comp.simple_param)
    if not names:
        return False
    for n in walk(comp.body):
        if n.type == "identifier" and n.text.decode() in names:
            return True
    return False


def _has_defaults(comp: Component) -> bool:
    if comp.params is None:
        return False
    return any(c.type in ("object_assignment_pattern", "assignment_pattern")
               for c in walk(comp.params))


def score_component(sf, comp: Component, issues: list[Issue]) -> Score:
    parts: list[PartScore] = []

    # --- effect-health (30) ---
    eh = 30
    notes = []
    n = _count(issues, "EFFECT_MISSING_DEPS")
    if n:
        eh -= 10 * n
        notes.append(f"{n} effect thiếu deps")
    n = _count(issues, "EFFECT_INCOMPLETE_DEPS")
    if n:
        eh -= 4 * n
        notes.append(f"{n} effect thiếu 1+ deps")
    n = _count(issues, "EFFECT_NO_CLEANUP")
    if n:
        eh -= 5 * n
        notes.append(f"{n} effect thiếu cleanup")
    n = _count(issues, "EFFECT_UNSTABLE_DEPS")
    if n:
        eh -= 4 * n
        notes.append(f"{n} dep không ổn định")
    n = _count(issues, "EFFECT_ASYNC")
    if n:
        eh -= 5 * n
        notes.append(f"{n} effect async")
    n = _count(issues, "EFFECT_TOO_LONG")
    if n:
        eh -= 2 * n
        notes.append(f"{n} effect quá dài")
    if not comp.effects:
        eh = min(eh, 20)
        notes.append("không có effect nào")
    eh = max(0, min(30, eh))
    parts.append(PartScore("Effect health", eh, 30, "; ".join(notes) or "sạch"))

    # --- purity (20) ---
    n = _count(issues, "RENDER_SIDE_EFFECT")
    pu = max(0, 20 - 10 * n)
    parts.append(PartScore("Render purity", pu, 20,
                           f"{n} side effect trong render" if n else "render pure"))

    # --- prop-driven (25) ---
    pd = 0
    pnotes = []
    has_params = comp.params is not None and bool(comp.prop_names or comp.simple_param)
    if has_params:
        pd += 10
    else:
        pnotes.append("không nhận props")
    if has_params and _props_used(sf, comp):
        pd += 5
    elif has_params:
        pnotes.append("props khai báo nhưng không dùng")
    hs = find_hardcoded(sf, comp)
    hc = 10 * max(0, (5 - len(hs))) // 5
    pd += hc
    if hs:
        pnotes.append(f"{len(hs)} giá trị hardcode")
    if not hs:
        pnotes.append("không hardcode")
    parts.append(PartScore("Prop-driven", pd, 25, "; ".join(pnotes)))

    # --- contract (15) ---
    ct = 0
    cnotes = []
    if comp.is_class:
        cnotes.append("class component — không có props contract")
    elif sf.is_tsx:
        if comp.typed:
            ct += 10
        elif has_params:
            cnotes.append("props chưa type (TSX)")
    else:
        cnotes.append("file JS — cân nhắc TSX để có contract type")
    if _has_defaults(comp):
        ct += 5
    else:
        cnotes.append("chưa có default value")
    parts.append(PartScore("Props contract", ct, 15, "; ".join(cnotes)))

    # --- reusability (10) ---
    ru = 0
    rnotes = []
    if comp.is_exported:
        ru += 5
    else:
        rnotes.append("không export")
    if comp.memoized:
        ru += 5
    parts.append(PartScore("Reusability", ru, 10,
                           " + ".join(rnotes) if rnotes else ("exported" + (", memo" if comp.memoized else ""))))

    total = sum(p.got for p in parts)
    verdict = next(v for th, v in VERDICTS if total >= th)
    return Score(total=total, verdict=verdict, parts=parts)


def score_file(sf, comps: list[Component], issues: list[Issue]) -> tuple[Score, dict[str, Score]]:
    """Trả về (score file = min các component, {name: score})."""
    per: dict[str, Score] = {}
    for comp in comps:
        per[comp.name] = score_component(sf, comp, issues)
    if not per:
        return Score(total=0, verdict=VERDICTS[-1][1], parts=[]), per
    worst = min(per.values(), key=lambda s: s.total)
    return worst, per
