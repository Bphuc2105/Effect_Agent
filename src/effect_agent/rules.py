"""Các rule giám sát effect + đánh giá mức "dynamic" của component.

Mỗi rule là hàm (sf, comp) -> list[Issue]. Issue mang theo `ref` — dữ liệu
context để fixes.py sinh auto-fix (nếu rule fix được).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field

from .parser import SourceFile, field, find, named, walk
from .nodes import (
    Component, Effect, find_hardcoded, find_map_without_key, effect_references,
)

SEV_ERROR = "error"
SEV_WARN = "warning"
SEV_INFO = "info"

# API tạo subscription/timer trong effect
_TIMER_FNS = {"setInterval", "setTimeout", "requestAnimationFrame"}
_SUB_METHODS = {"addEventListener", "subscribe", "connect"}
_NEW_CLASSES = {"WebSocket", "ResizeObserver", "IntersectionObserver", "EventSource"}


@dataclass
class Issue:
    rule: str
    severity: str
    line: int
    title: str
    detail: str
    fix_hint: str
    fixable: bool = False
    ref: dict = dc_field(default_factory=dict)


def _detect_subs(sf: SourceFile, effect: Effect) -> list[dict]:
    """Phát hiện subscription/timer bên trong effect callback."""
    specs: list[dict] = []
    cb = effect.callback
    seen_stmts: set[int] = set()

    # timer: mọi lời gọi setInterval/setTimeout/requestAnimationFrame
    for call in find(cb, "call_expression"):
        fn = field(call, "function")
        if fn is None or fn.type != "identifier":
            continue
        if fn.text.decode() not in _TIMER_FNS:
            continue
        var = None
        p = call.parent
        if p is not None and p.type == "variable_declarator":
            nm = p.named_children[0] if p.named_children else None
            if nm is not None and nm.type == "identifier":
                var = nm.text.decode()
        specs.append({
            "kind": "timer", "api": fn.text.decode(), "var": var,
            "line": sf.line_of(call), "node": call, "simple": var is not None,
        })
        seen_stmts.add(id(call))

    # event/subscription: call dạng obj.method(...)
    for call in find(cb, "call_expression"):
        if id(call) in seen_stmts:
            continue
        fn = field(call, "function")
        if fn is None or fn.type != "member_expression":
            continue
        prop = field(fn, "property")
        if prop is None:
            continue
        prop_name = prop.text.decode()
        if prop_name in _SUB_METHODS:
            args = field(call, "arguments")
            arg_names = [a.text.decode() for a in named(args)] if args is not None else []
            handler = arg_names[1] if len(arg_names) > 1 else None
            simple = prop_name == "addEventListener" and len(arg_names) == 2 \
                and re.match(r"^[A-Za-z_$][\w$]*$", handler or "") is not None
            obj = field(fn, "object")
            specs.append({
                "kind": "event" if prop_name == "addEventListener" else "sub",
                "api": prop_name,
                "target": sf.text_of(obj) if obj is not None else sf.text_of(fn),
                "args": arg_names,
                "handler": handler,
                "line": sf.line_of(call), "node": call, "simple": simple,
            })

    # new WebSocket(...) / new ResizeObserver(...) ...
    for newx in find(cb, "new_expression"):
        ctor = field(newx, "constructor")
        if ctor is not None and ctor.type == "identifier" and ctor.text.decode() in _NEW_CLASSES:
            specs.append({
                "kind": "class", "api": ctor.text.decode(), "var": None,
                "line": sf.line_of(newx), "node": newx, "simple": False,
            })
    return specs


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def rule_effect_missing_deps(sf: SourceFile, comp: Component) -> list[Issue]:
    out = []
    for i, e in enumerate(comp.effects):
        if e.deps is not None:
            continue
        refs = effect_references(sf, comp, e)
        out.append(Issue(
            rule="EFFECT_MISSING_DEPS", severity=SEV_ERROR, line=e.line,
            title=f"{e.kind} không có dependency array",
            detail=(f"`{e.kind}` (dòng {e.line}) chạy lại sau MỌI render vì thiếu dependency array. "
                    + (f"Giá trị nên đưa vào deps: {', '.join('`'+r+'`' for r in refs)}."
                       if refs else "Nên dùng `[]` nếu effect chỉ chạy một lần.")),
            fix_hint=f"Bổ sung dependency array {refs if refs else '[]'}.",
            fixable=True,
            ref={"effect_index": i, "deps": refs},
        ))
    return out


def rule_effect_incomplete_deps(sf: SourceFile, comp: Component) -> list[Issue]:
    out = []
    for i, e in enumerate(comp.effects):
        if e.deps is None:
            continue
        dep_ids = [d for d in e.deps_names if re.match(r"^[A-Za-z_$][\w$]*$", d or "")]
        refs = effect_references(sf, comp, e)
        missing = [r for r in refs if r not in dep_ids]
        if not missing:
            continue
        out.append(Issue(
            rule="EFFECT_INCOMPLETE_DEPS", severity=SEV_WARN, line=e.line,
            title=f"{e.kind} thiếu dependency",
            detail=(f"Callback dùng tới {', '.join('`'+r+'`' for r in missing)} nhưng deps hiện tại "
                    f"là [{', '.join(e.deps_names)}] → effect không chạy lại khi các giá trị đó đổi "
                    "(stale closure / bug ẩn)."),
            fix_hint=f"Thêm {', '.join(missing)} vào dependency array.",
            fixable=True,
            ref={"effect_index": i, "missing": missing},
        ))
    return out


def rule_effect_unstable_deps(sf: SourceFile, comp: Component) -> list[Issue]:
    out = []
    for i, e in enumerate(comp.effects):
        if e.deps is None:
            continue
        bad = []
        for c in named(e.deps):
            if c.type != "identifier":
                bad.append(sf.text_of(c).splitlines()[0].strip()[:40])
        if not bad:
            continue
        out.append(Issue(
            rule="EFFECT_UNSTABLE_DEPS", severity=SEV_WARN, line=e.line,
            title="Dependency là giá trị tạo mới mỗi render",
            detail=(f"deps chứa {', '.join('`'+b+'`' for b in bad)} — object/array/function literal "
                    "được tạo mới mỗi render nên effect chạy lại liên tục."),
            fix_hint=("Đưa object/array/function ra ngoài effect và bọc trong useMemo/useCallback, "
                      "hoặc chỉ dep vào các trường nguyên thủy."),
            fixable=False,
            ref={"effect_index": i},
        ))
    return out


def rule_effect_no_cleanup(sf: SourceFile, comp: Component) -> list[Issue]:
    out = []
    for i, e in enumerate(comp.effects):
        if e.has_cleanup:
            continue
        specs = _detect_subs(sf, e)
        if not specs:
            continue
        descs = []
        for s in specs:
            if s["kind"] == "timer":
                v = f" (biến `{s['var']}`)" if s["var"] else ""
                descs.append(f"timer `{s['api']}`{v}")
            elif s["kind"] == "event":
                descs.append(f"listener `{s['args'][0]}` trên {s['target']}")
            else:
                descs.append(f"subscription `{s['api']}`")
        fixable = all(s["simple"] for s in specs)
        out.append(Issue(
            rule="EFFECT_NO_CLEANUP", severity=SEV_WARN, line=e.line,
            title=f"{e.kind} tạo subscription/timer nhưng không có cleanup",
            detail=("Effect đăng ký " + " và ".join(descs) + " nhưng không `return` cleanup function. "
                    "Memory leak + listener/timer chồng chất mỗi lần unmount/remount."),
            fix_hint=("Thêm `return () => ...` để hủy "
                      + ("các subscription/timer trên." if not fixable
                         else "các subscription/timer (agent có thể tự thêm).")),
            fixable=fixable,
            ref={"effect_index": i, "specs": specs},
        ))
    return out


def rule_effect_async(sf: SourceFile, comp: Component) -> list[Issue]:
    out = []
    for i, e in enumerate(comp.effects):
        if not e.is_async:
            continue
        out.append(Issue(
            rule="EFFECT_ASYNC", severity=SEV_WARN, line=e.line,
            title=f"{e.kind} async — không trả được cleanup",
            detail=("Callback async trả về Promise thay vì cleanup function → React sẽ không bao giờ gọi "
                    "cleanup. Đây là anti-pattern phổ biến."),
            fix_hint=("Định nghĩa function async BÊN TRONG effect rồi gọi nó: "
                      "`const run = async () => { ... }; run();` — cleanup thì `return` trực tiếp."),
            fixable=False,
            ref={"effect_index": i},
        ))
    return out


def rule_render_side_effect(sf: SourceFile, comp: Component) -> list[Issue]:
    out = []
    if comp.is_class:
        return out
    body = comp.body
    for stmt in body.children:
        if stmt.type != "expression_statement":
            continue
        call = stmt.named_children[0] if stmt.named_children else None
        if call is None or call.type != "call_expression":
            continue
        fn = field(call, "function")
        if fn is None:
            continue
        name = fn.text.decode() if fn.type == "identifier" else None
        hit = None
        if name is not None and re.match(r"^set[A-Z]\w*$", name) and name in comp.state_setters:
            hit = f"gọi `{name}()` (setState) trực tiếp trong render"
        elif name in ("fetch", "alert"):
            hit = f"gọi I/O `{name}()` trực tiếp trong render"
        elif fn.type == "member_expression":
            obj = field(fn, "object")
            obj_txt = sf.text_of(obj) if obj is not None else ""
            if obj_txt in ("document", "localStorage", "sessionStorage"):
                hit = f"chạm `{sf.text_of(fn)}(...)` trực tiếp trong render"
        if hit is None:
            continue
        out.append(Issue(
            rule="RENDER_SIDE_EFFECT", severity=SEV_ERROR, line=sf.line_of(stmt),
            title=f"Side effect trong render: {hit}",
            detail=("Render phải là pure. Lệnh này chạy mỗi lần render (kể cả render do chính nó gây ra) "
                    "→ vòng lặp vô hạn / side effect lặp."),
            fix_hint=f"Di chuyển lệnh này vào `useEffect` (deps phù hợp) hoặc event handler.",
            fixable=False,
            ref={"line": sf.line_of(stmt)},
        ))
    return out


def rule_jsx_hardcoded(sf: SourceFile, comp: Component) -> list[Issue]:
    hs = find_hardcoded(sf, comp)
    if not hs:
        return []
    by_attr: dict[str, list] = {}
    for h in hs:
        by_attr.setdefault(h.attr or "<biểu thức>", []).append(h)
    parts = []
    for attr, items in by_attr.items():
        vals = ", ".join(f"`{i.value}`" for i in items[:3])
        parts.append(f"`{attr}`: {vals}" + (f" (+{len(items)-3})" if len(items) > 3 else ""))
    return [Issue(
        rule="JSX_HARDCODED", severity=SEV_INFO, line=hs[0].line,
        title=f"{len(hs)} giá trị hardcode trong JSX — không parameterized",
        detail="Giá trị cứng trong markup: " + "; ".join(parts) +
               ". Component không tái sử dụng được cho ngữ cảnh khác — cần biến chúng thành props.",
        fix_hint="Tạo props tương ứng (mặc định = giá trị hiện tại) và thay trong JSX. "
                 "Agent tự làm được với `--extract-props`.",
        fixable=True,
        ref={"hardcoded": hs},
    )]


def rule_no_props(sf: SourceFile, comp: Component) -> list[Issue]:
    if comp.is_class:
        return []
    if comp.params is not None and (comp.prop_names or comp.simple_param):
        return []
    return [Issue(
        rule="NO_PROPS", severity=SEV_INFO, line=comp.line,
        title="Component không nhận props — không phải dynamic component",
        detail=(f"`{comp.name}` không có tham số props nên mọi thứ trong markup đều cố định. "
                "Dynamic component phải nhận được dữ liệu từ cha."),
        fix_hint="Thêm props (hoặc để agent extract các giá trị hardcode thành props).",
        fixable=False,
        ref={},
    )]


def rule_props_untyped(sf: SourceFile, comp: Component) -> list[Issue]:
    if comp.is_class or not sf.is_tsx:
        return []
    if comp.typed:
        return []
    if comp.params is None or not (comp.prop_names or comp.simple_param):
        return []
    return [Issue(
        rule="PROPS_UNTYPED", severity=SEV_INFO, line=comp.line,
        title="Props chưa được type (TSX)",
        detail=(f"`{comp.name}` dùng TSX nhưng props chưa có type → mất contract, không tự document được. "
                "Dynamic component cần interface props rõ ràng."),
        fix_hint="Thêm interface `XProps` và annotate param.",
        fixable=True,
        ref={},
    )]


def rule_missing_key(sf: SourceFile, comp: Component) -> list[Issue]:
    out = []
    for m in find_map_without_key(sf, comp):
        pn = m["param"]
        out.append(Issue(
            rule="MISSING_KEY", severity=SEV_WARN, line=m["line"],
            title="JSX trong `.map()` thiếu `key`",
            detail=(f"Phần tử render từ `.map()` (dòng {m['line']}) không có thuộc tính `key` → React phải "
                    "re-render toàn bộ list, dễ lỗi state giữa các item."),
            fix_hint=(f"Thêm `key={{{pn}}}`" if pn else "Thêm `key={item.id}` (trường duy nhất)."),
            fixable=pn is not None,
            ref={"opening": m["opening"], "param": pn, "node": m["node"]},
        ))
    return out


def rule_effect_too_long(sf: SourceFile, comp: Component) -> list[Issue]:
    out = []
    for i, e in enumerate(comp.effects):
        if e.lines <= 25:
            continue
        out.append(Issue(
            rule="EFFECT_TOO_LONG", severity=SEV_INFO, line=e.line,
            title=f"{e.kind} dài {e.lines} dòng — nên tách thành custom hook",
            detail=("Effect chứa nhiều lo → khó theo dõi deps, dễ thiếu cleanup. "
                    "Mỗi hiệu ứng riêng biệt nên là một `useEffect` hoặc custom hook `useX`."),
            fix_hint="Tách effect này thành custom hook (vd `useCountdown`) hoặc chia nhỏ hơn.",
            fixable=False,
            ref={"effect_index": i},
        ))
    return out


def rule_class_component(sf: SourceFile, comp: Component) -> list[Issue]:
    if not comp.is_class:
        return []
    return [Issue(
        rule="CLASS_COMPONENT", severity=SEV_INFO, line=comp.line,
        title="Class component — cân nhắc chuyển sang function component",
        detail=("Lifecycle methods (componentDidMount/Update) là các 'effect' dạng cũ. "
                "Function component + hooks dễ giám sát và dễ biến thành dynamic component hơn. "
                "Agent chưa phân tích sâu lifecycle class."),
        fix_hint="Chuyển sang function component + useEffect tương ứng.",
        fixable=False,
        ref={},
    )]


RULES = [
    rule_class_component,
    rule_effect_missing_deps,
    rule_effect_incomplete_deps,
    rule_effect_unstable_deps,
    rule_effect_no_cleanup,
    rule_effect_async,
    rule_render_side_effect,
    rule_jsx_hardcoded,
    rule_no_props,
    rule_props_untyped,
    rule_missing_key,
    rule_effect_too_long,
]


def run_rules(sf: SourceFile, comps: list[Component]) -> list[Issue]:
    issues: list[Issue] = []
    for ci, comp in enumerate(comps):
        for rule in RULES:
            for issue in rule(sf, comp):
                issue.ref.setdefault("comp_index", ci)
                issues.append(issue)
    issues.sort(key=lambda x: (x.line, x.severity != SEV_ERROR, x.rule))
    return issues
