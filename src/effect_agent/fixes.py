"""Auto-fix: sinh các chỉnh sửa dạng span-edit từ issues + áp dụng vào source.

Mọi edit được áp dụng từ cuối file ngược lên để offset không bị lệch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field

from .parser import SourceFile, field, find, named
from .nodes import Component
from .rules import Issue


@dataclass
class Edit:
    start: int
    end: int
    text: str
    label: str


@dataclass
class FixResult:
    source: str
    edits: list[Edit] = dc_field(default_factory=list)
    skipped: list[str] = dc_field(default_factory=list)

    def applied(self) -> list[str]:
        return [e.label for e in self.edits]


def _indent_of(sf: SourceFile, line_1based: int) -> str:
    lines = sf.text.splitlines()
    if 1 <= line_1based <= len(lines):
        ln = lines[line_1based - 1]
        return ln[: len(ln) - len(ln.lstrip())]
    return "  "


def _component_scope_names(sf: SourceFile, comp: Component) -> set[str]:
    """Các tên đã khai báo trong scope của component (để tránh đặt tên prop trùng)."""
    names: set[str] = set()
    for n in find(comp.body, "identifier"):
        p = n.parent
        if p is None:
            continue
        if p.type == "variable_declarator" and p.named_children and p.named_children[0] is n:
            names.add(n.text.decode())
    for c in find(comp.body, "function_declaration"):
        first = c.named_children[0] if c.named_children else None
        if first is not None and first.type == "identifier":
            names.add(first.text.decode())
    return names


# ---------------------------------------------------------------------------
# Các fixer — mỗi cái nhận (sf, comp, issue, edits, skipped)
# ---------------------------------------------------------------------------


def fix_missing_deps(sf, comp, issue, edits, skipped):
    ref = issue.ref
    eff = comp.effects[ref["effect_index"]]
    deps = ref.get("deps") or []
    ind = _indent_of(sf, eff.line)
    cb_end = eff.callback.end_byte
    if deps:
        insert = f",\n{ind}[{', '.join(deps)}]"
    else:
        insert = f",\n{ind}[]"
    edits.append(Edit(cb_end, cb_end, insert,
                      f"{eff.kind} (dòng {eff.line}): thêm dependency array [{', '.join(deps) or 'empty'}]"))


def fix_incomplete_deps(sf, comp, issue, edits, skipped):
    ref = issue.ref
    eff = comp.effects[ref["effect_index"]]
    missing = ref.get("missing") or []
    if eff.deps is None:
        skipped.append("EFFECT_INCOMPLETE_DEPS không fix được (deps node thiếu)")
        return
    if eff.deps_names:
        pos = eff.deps.end_byte - 1  # trước ']'
        text = ", " + ", ".join(missing)
    else:
        # array rỗng []
        pos = eff.deps.start_byte + 1  # sau '['
        text = ", ".join(missing)
    edits.append(Edit(pos, pos, text,
                      f"{eff.kind} (dòng {eff.line}): bổ sung deps {missing}"))


def fix_no_cleanup(sf, comp, issue, edits, skipped):
    ref = issue.ref
    eff = comp.effects[ref["effect_index"]]
    specs = [s for s in ref.get("specs", []) if s.get("simple")]
    if not specs or len(specs) != len(ref.get("specs", [])):
        skipped.append(f"Cleanup (dòng {eff.line}): có subscription không tự cleanup được "
                       "(new WebSocket/subscribe…) — chỉ gợi ý")
        return
    body = eff.body
    if body is None or body.type != "statement_block":
        skipped.append(f"Cleanup (dòng {eff.line}): callback không phải block — bỏ qua")
        return

    stmts = []
    inner_ind = _indent_of(sf, eff.line) + "  "
    for s in specs:
        if s["kind"] == "timer":
            clear = {"setInterval": "clearInterval", "setTimeout": "clearTimeout",
                     "requestAnimationFrame": "cancelAnimationFrame"}[s["api"]]
            stmts.append(f"{inner_ind}{clear}({s['var']});")
        elif s["kind"] == "event":
            t, h = s["args"][0], s["handler"]
            stmts.append(f'{inner_ind}{s["target"]}.removeEventListener({t}, {h});')

    # thay thế phạm vi [indent của dòng '}' cuối, tới '}' ] để giữ format ổn định
    close = body.children[-1]
    line_start = sf.text.rfind("\n", 0, close.start_byte) + 1
    ind_close = sf.text[line_start:close.start_byte]
    inner = ind_close + "  "
    if len(stmts) == 1:
        new_lines = [inner + "return () => " + stmts[0].strip(), ind_close + "}"]
    else:
        new_lines = ([inner + "return () => {"]
                     + [inner + "  " + s.strip() for s in stmts]
                     + [inner + "}", ind_close + "}"])
    if ind_close.strip():
        # dòng đóng có nội dung lạ — an toàn: chèn trước '}' thay vì thay phạm vi
        pos = close.start_byte
        text = "\n".join(l for l in new_lines) + "\n"
        edits.append(Edit(pos, pos, text,
                          f"{eff.kind} (dòng {eff.line}): thêm cleanup function "
                          f"({len(specs)} lệnh hủy)"))
        return
    edits.append(Edit(line_start, close.end_byte, "\n".join(new_lines),
                      f"{eff.kind} (dòng {eff.line}): thêm cleanup function "
                      f"({len(specs)} lệnh hủy)"))


def fix_missing_key(sf, comp, issue, edits, skipped):
    ref = issue.ref
    opening = ref["opening"]
    param = ref.get("param")
    if not param:
        return
    name_node = None
    for c in opening.named_children:
        if c.type in ("jsx_name", "identifier"):
            name_node = c
            break
    if name_node is None:
        name_node = opening.named_children[0] if opening.named_children else opening.children[0]
    pos = name_node.end_byte
    edits.append(Edit(pos, pos, f" key={{{param}}}",
                      f"JSX (dòng {issue.line}): thêm key={{{param}}}"))


def _attr_to_prop(attr: str) -> str:
    """Tên thuộc tính JSX → prop hợp lệ (data-testid → dataTestid)."""
    parts = re.split(r"[-_]", attr)
    out = parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:] if p)
    if not out or not re.match(r"^[A-Za-z_$]", out):
        out = "p" + out
    return out


def _prop_name_for(sf, comp, attr: str, taken: set[str]) -> str:
    base = _attr_to_prop(attr)
    name = base
    i = 2
    while name in taken:
        name = f"{base}{i}"
        i += 1
    taken.add(name)
    return name


def _default_literal(kind: str, value: str) -> str:
    if kind == "string":
        return value  # đã gồm nháy
    return value


def _anchor_before(comp: Component) -> int:
    """Vị trí chèn interface: đầu statement/export chứa component."""
    n = comp.node
    while n is not None and n.type not in ("program", "statement_block"):
        if n.type == "function_declaration" and n.parent is not None \
                and n.parent.type == "export_statement":
            return n.parent.start_byte
        if n.type in ("export_statement", "lexical_declaration", "variable_declaration",
                      "expression_statement", "function_declaration", "class_declaration"):
            return n.start_byte
        n = n.parent
    return comp.node.start_byte


def fix_extract_props(sf, comp, issue, edits, skipped):
    """Biến giá trị hardcode trong JSX thành props (kèm default + type nếu TSX)."""
    if comp.is_class:
        return
    hs = issue.ref.get("hardcoded") or []
    if not hs:
        return
    try:
        _do_extract_props(sf, comp, hs, edits, skipped)
    except Exception as ex:  # an toàn: bỏ qua extraction nếu gặp shape lạ
        skipped.append(f"Extract props cho {comp.name}: bỏ qua ({type(ex).__name__}: {ex})")


def _do_extract_props(sf, comp, hs, edits, skipped):
    scope_names = _component_scope_names(sf, comp)
    taken = set(scope_names) | set(comp.prop_names) | ({comp.simple_param} if comp.simple_param else set())
    # tránh đụng tên import
    from .parser import import_names
    taken |= set(import_names(sf.root))

    new_props: list[tuple[str, str, str]] = []  # (name, default_literal, type)
    for h in hs:
        name = _prop_name_for(sf, comp, h.attr or "value", taken)
        new_props.append((name, _default_literal(h.kind, h.value),
                          {"string": "string", "number": "number", "boolean": "boolean"}.get(h.kind, "any")))
    if not new_props:
        return

    # các edit của extraction — chỉ commit vào `edits` nếu signature cập nhật được
    local: list[Edit] = []

    # 1) mapping node → prop name, rồi thay giá trị trong JSX
    node_to_name: dict[int, str] = {}
    for h, (name, d, t) in zip(hs, new_props):
        node_to_name[id(h.node)] = name
    for h in hs:
        nm = node_to_name[id(h.node)]
        parent = h.node.parent
        if parent is not None and parent.type == "jsx_expression":
            local.append(
                Edit(h.node.start_byte, h.node.end_byte, nm,
                     f"JSX: {h.attr}={{{h.value.strip(chr(34))}}} → {h.attr}={{{nm}}}")
            )
        else:
            local.append(
                Edit(h.node.start_byte, h.node.end_byte, "{%s}" % nm,
                     f'JSX: {h.attr}="{h.value.strip(chr(34))}" → {h.attr}={{{nm}}}')
            )

    # 2) cập nhật signature
    params = comp.params
    typed_already = comp.typed
    entries = ", ".join(f"{n} = {d}" for n, d, t in new_props)
    ok = False

    if params is not None:
        # tìm object_pattern (có thể bọc trong required_parameter)
        op = None
        for c in named(params):
            if c.type == "object_pattern":
                op = c
            elif c.type in ("required_parameter", "optional_parameter", "assignment_pattern"):
                for ch in c.children:
                    if ch.type == "object_pattern":
                        op = ch
        if op is not None:
            # chèn sau entry cuối của pattern để dấu phẩy đúng chỗ
            entry_types = ("shorthand_property_identifier_pattern", "property_identifier_pattern",
                           "object_assignment_pattern", "shorthand_property_identifier")
            last_entry_end = None
            for c in op.children:
                if c.type in entry_types:
                    last_entry_end = c.end_byte
            if last_entry_end is not None:
                pos, insert = last_entry_end, f", {entries}"
            else:
                pos, insert = op.children[-1].start_byte, entries  # pattern rỗng {}
            local.append(Edit(pos, pos, insert,
                              f"Signature: thêm props {entries} (mặc định giữ giá trị cũ)"))
            ok = True
        elif comp.simple_param:
            # const f = (props) => {}  → thêm dòng destructure đầu body (giữ indent)
            first = comp.body.children[1]  # sau '{'
            line = f"const {{ {entries} }} = {comp.simple_param};"
            line_start = sf.text.rfind("\n", 0, first.start_byte) + 1
            ind = sf.text[line_start:first.start_byte]
            if ind.strip():
                local.append(Edit(first.start_byte, first.start_byte, line + "\n",
                                  f"Body: destructure props mới từ `{comp.simple_param}`"))
            else:
                local.append(Edit(line_start, first.start_byte, ind + line + "\n" + ind,
                                  f"Body: destructure props mới từ `{comp.simple_param}`"))
            ok = True
        elif not params.named_children:
            # params rỗng () → chèn object pattern vào giữa hai ngoặc
            open_p = params.children[0]
            insert = "{ " + entries + " }"
            local.append(Edit(open_p.end_byte, open_p.end_byte, insert,
                              f"Signature: thêm props {entries} vào params rỗng"))
            ok = True
        else:
            skipped.append(f"{comp.name}: signature params lạ — không tự thêm props được")
    else:
        skipped.append(f"{comp.name}: không có formal params node — cân nhắc thêm props thủ công")

    if not ok:
        return  # bỏ toàn bộ extraction của component này

    # 3) annotate + interface cho TSX chưa typed
    if sf.is_tsx and not typed_already:
        if params is not None:
            local.append(Edit(params.end_byte - 1, params.end_byte - 1, f": {comp.name}Props",
                              f"Signature: annotate {comp.name}Props"))
        lines = [f"interface {comp.name}Props {{"]
        for n, d, t in new_props:
            lines.append(f"  {n}?: {t};")
        lines.append("}")
        iface = "\n".join(lines) + "\n\n"
        local.append(Edit(_anchor_before(comp), _anchor_before(comp), iface,
                          f"Thêm interface {comp.name}Props"))

    edits.extend(local)


def _react_import_edit(sf) -> Edit | None:
    """Edit để có `memo` trong import react — gộp vào import cũ nếu có."""
    for imp in find(sf.root, "import_statement"):
        src = imp.named_children[-1] if imp.named_children else None
        if src is None or src.type != "string":
            continue
        if src.text.decode().strip("\"'") != "react":
            continue
        clause = imp.named_children[0] if imp.named_children else None
        if clause is not None and clause.type == "import_clause":
            named_imp = next((c for c in clause.children if c.type == "named_imports"), None)
            if named_imp is not None:
                open_b = named_imp.children[0]
                return Edit(open_b.end_byte, open_b.end_byte, " memo,",
                            "Thêm memo vào import react hiện có")
            return Edit(clause.end_byte, clause.end_byte, ", { memo }",
                        "Thêm { memo } vào import react hiện có")
        return None  # namespace import — thêm dòng mới
    return Edit(0, 0, 'import { memo } from "react";\n',
                "Thêm import memo từ react")


def fix_add_memo(sf, comp, issue, edits, skipped):
    """Bọc component vào React.memo (chỉ với shape quen thuộc)."""
    if comp.is_class or comp.memoized:
        skipped.append(f"{comp.name}: skip memo (class/đã memo)")
        return
    # kiểm tra import memo
    has_memo_import = any(n.text.decode() == "memo" for n in find(sf.root, "identifier")
                          if n.parent is not None and n.parent.type == "import_specifier")
    if comp.node.type == "function_declaration":
        # export default function Name(...
        fn_kw = None
        for c in comp.node.children:
            if c.type == "function":
                fn_kw = c
                break
        if fn_kw is None:
            skipped.append(f"{comp.name}: không tìm được keyword function")
            return
        edits.append(Edit(fn_kw.start_byte, fn_kw.start_byte, "memo(",
                          f"Bọc {comp.name} trong memo("))
        # đóng ')' sau '}' cuối của function_declaration
        edits.append(Edit(comp.node.end_byte, comp.node.end_byte, ")",
                          f"Đóng ) cho memo của {comp.name}"))
    else:
        # const X = (...) => {}  — node là arrow_function
        fp = comp.node.children[0] if comp.node.children else None
        open_p = fp.children[0] if (fp is not None and fp.type == "formal_parameters"
                                    and fp.children) else None
        if open_p is None or open_p.type != "(":
            skipped.append(f"{comp.name}: không phải arrow function — skip memo")
            return
        edits.append(Edit(open_p.start_byte, open_p.start_byte, "memo(",
                          f"Bọc {comp.name} trong memo("))
        edits.append(Edit(comp.node.end_byte, comp.node.end_byte, ")",
                          f"Đóng ) cho memo của {comp.name}"))

    # import memo (gộp vào import react cũ nếu được)
    if not has_memo_import:
        imp_edit = _react_import_edit(sf)
        if imp_edit is None:
            imp_edit = Edit(0, 0, 'import { memo } from "react";\n',
                            "Thêm import memo từ react")
        edits.append(imp_edit)


def _all_fixers(extract_props: bool):
    m = {
        "EFFECT_MISSING_DEPS": fix_missing_deps,
        "EFFECT_INCOMPLETE_DEPS": fix_incomplete_deps,
        "EFFECT_NO_CLEANUP": fix_no_cleanup,
        "MISSING_KEY": fix_missing_key,
    }
    if extract_props:
        m["JSX_HARDCODED"] = lambda sf, c, i, e, s: fix_extract_props(sf, c, i, e, s)
    return m


def apply_fixes(sf: SourceFile, comps: list[Component], issues: list[Issue],
                extract_props: bool = True, add_memo: bool = False) -> FixResult:
    edits: list[Edit] = []
    skipped: list[str] = []
    fixers = _all_fixers(extract_props)

    # gom issue theo (comp, rule) để extraction chỉ chạy 1 lần/component
    per_comp_extract: dict[int, Issue] = {}
    for iss in issues:
        if iss.rule == "JSX_HARDCODED" and extract_props:
            per_comp_extract.setdefault(iss.ref.get("comp_index", 0), iss)
        else:
            fx = fixers.get(iss.rule)
            if fx is not None and iss.fixable:
                fx(sf, comps[iss.ref.get("comp_index", 0)], iss, edits, skipped)
    for ci, iss in per_comp_extract.items():
        fix_extract_props(sf, comps[ci], iss, edits, skipped)

    if add_memo:
        for ci, comp in enumerate(comps):
            if comp.memoized:
                continue
            dummy = Issue(rule="ADD_MEMO", severity="info", line=comp.line,
                          title="", detail="", fix_hint="", fixable=True, ref={"comp_index": ci})
            fix_add_memo(sf, comp, dummy, edits, skipped)

    edits.sort(key=lambda e: e.start)
    # bỏ edit chồng lấn (giữ edit trước)
    clean: list[Edit] = []
    last_end = -1
    for e in edits:
        if e.start < last_end:
            skipped.append(f"Bỏ edit chồng lấn: {e.label}")
            continue
        clean.append(e)
        last_end = max(last_end, e.end)

    # áp dụng ngược
    out = sf.text
    for e in reversed(clean):
        out = out[:e.start] + e.text + out[e.end:]

    return FixResult(source=out, edits=clean, skipped=skipped)
