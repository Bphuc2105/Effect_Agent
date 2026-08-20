"""Trích xuất ngữ nghĩa từ AST: component, useEffect, references, JSX literals."""

from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field
from typing import Iterable

from .parser import SourceFile, field, find, named, walk

HOOK_NAMES = ("useEffect", "useLayoutEffect", "useInsertionEffect")

# Tên toàn cầu / thường gặp không cần liệt kê vào deps
_GLOBALS = {
    "console", "Math", "JSON", "Object", "Array", "String", "Number", "Boolean",
    "Promise", "Map", "Set", "Date", "RegExp", "Error", "parseInt", "parseFloat",
    "isNaN", "isFinite", "encodeURIComponent", "decodeURIComponent", "URL",
    "window", "document", "navigator", "localStorage", "sessionStorage",
    "setTimeout", "setInterval", "clearTimeout", "clearInterval",
    "requestAnimationFrame", "cancelAnimationFrame", "fetch", "alert",
    "React", "PropTypes", "Fragment", "Children", "createContext",
    "useCallback", "useMemo", "useRef", "useState", "useContext",
    "useEffect", "useLayoutEffect", "useInsertionEffect", "useId", "useTransition",
    "useDeferredValue", "useImperativeHandle", "useDebugValue", "useSyncExternalStore",
    "Infinity", "NaN", "undefined", "globalThis",
}


@dataclass
class Effect:
    """Một lời gọi useEffect/useLayoutEffect."""

    kind: str          # useEffect | useLayoutEffect | useInsertionEffect
    node: object       # call_expression
    callback: object   # arrow_function / function
    deps: object | None  # array node, None nếu không có
    deps_names: list[str]
    has_cleanup: bool
    line: int
    is_async: bool
    body: object  # statement_block của callback (hoặc expression)

    @property
    def lines(self) -> int:
        return self.callback.end_point[0] - self.callback.start_point[0] + 1


@dataclass
class Hardcoded:
    """Giá trị hardcode trong JSX — ứng viên để biến thành prop."""

    node: object        # string / number node
    attr: str | None    # tên thuộc tính JSX (nếu là jsx_attribute), None nếu trong biểu thức
    value: str          # giá trị gốc
    kind: str           # string | number | boolean
    line: int


@dataclass
class Component:
    name: str
    node: object                    # function_declaration / arrow_function / function
    body: object                    # statement_block
    params: object | None           # formal_parameters
    line: int
    is_exported: bool
    is_default: bool
    typed: bool                     # params có annotation (TSX)
    prop_names: list[str] = dc_field(default_factory=list)
    simple_param: str | None = None  # nếu params là 1 identifier (vd: props)
    state_setters: set[str] = dc_field(default_factory=set)  # setX từ useState
    effects: list[Effect] = dc_field(default_factory=list)
    is_class: bool = False
    memoized: bool = False


# ---------------------------------------------------------------------------
# Component
# ---------------------------------------------------------------------------


def _param_names(params) -> tuple[list[str], str | None]:
    """Trả về (danh sách prop names, simple_param)."""
    if params is None:
        return [], None
    simple = None
    props: list[str] = []

    def _from_pattern(op):
        for p in op.children:
            if p.type in ("shorthand_property_identifier_pattern", "shorthand_property_identifier"):
                props.append(p.text.decode())
            elif p.type == "property_identifier_pattern":
                nm = field(p, "name") or (named(p)[0] if named(p) else None)
                if nm is not None:
                    props.append(nm.text.decode())
            elif p.type == "object_assignment_pattern":
                # { b = 1 } -> tên là nút con đầu (shorthand...)
                ids = [c for c in p.children if c.type in ("shorthand_property_identifier_pattern", "identifier")]
                if ids:
                    props.append(ids[0].text.decode())
            elif p.type == "assignment_pattern":
                lhs = field(p, "name")
                if lhs is not None and lhs.type == "identifier":
                    props.append(lhs.text.decode())

    for c in named(params):
        node = c
        # hạ xuống wrapper: required_parameter / optional_parameter / assignment_pattern / default_parameter
        if node.type in ("required_parameter", "optional_parameter", "assignment_pattern", "default_parameter"):
            inner = None
            for ch in node.children:
                if ch.type in ("object_pattern", "identifier", "assignment_pattern"):
                    inner = ch
                    break
            if inner is None:
                continue
            if inner.type == "identifier":
                simple = simple or inner.text.decode()
            elif inner.type == "object_pattern":
                _from_pattern(inner)
            elif inner.type == "assignment_pattern":
                lhs = field(inner, "name")
                if lhs is not None:
                    if lhs.type == "identifier":
                        simple = simple or lhs.text.decode()
                    elif lhs.type == "object_pattern":
                        _from_pattern(lhs)
        elif c.type == "identifier":
            simple = c.text.decode()
        elif c.type == "object_pattern":
            _from_pattern(c)
    return props, simple


def _is_component_fn(name: str, body) -> bool:
    if not re.match(r"^[A-Z]", name):
        return False
    if body is None:
        return False
    return any(n.type in ("jsx_element", "jsx_self_closing_element") for n in walk(body))


def find_components(sf: SourceFile) -> list[Component]:
    coms: list[Component] = []
    root = sf.root

    # class component (đánh dấu, không phân tích sâu)
    for cls in find(root, "class_declaration"):
        nm = field(cls, "name")
        if nm is not None and re.match(r"^[A-Z]", nm.text.decode()):
            coms.append(Component(
                name=nm.text.decode(), node=cls, body=cls, params=None,
                line=sf.line_of(cls), is_exported=_is_exported(cls), is_default=_is_default_export(cls),
                typed=False, is_class=True,
            ))

    # function_declaration (top-level hoặc trong export_statement)
    for fn in find(root, "function_declaration"):
        nm = field(fn, "name")
        if nm is None:
            continue
        name = nm.text.decode()
        body = field(fn, "body")
        if not _is_component_fn(name, body):
            continue
        params = field(fn, "parameters")
        props, simple = _param_names(params)
        coms.append(_make_component(sf, name, fn, body, params, props, simple,
                                    is_exported=_is_exported(fn), is_default=_is_default_export(fn)))

    # export default memo(function X(){...}) / forwardRef(...)
    for exp in find(root, "export_statement"):
        decl = field(exp, "declaration")
        expr = decl if (decl is not None and decl.type == "call_expression") else None
        if expr is None:
            expr = next((c for c in exp.named_children if c.type == "call_expression"), None)
        if expr is None:
            continue
        ctor = field(expr, "function")
        if ctor is None or ctor.text.decode() not in ("memo", "forwardRef"):
            continue
        inner_args = field(expr, "arguments")
        inner = named(inner_args)[0] if inner_args is not None and named(inner_args) else None
        if inner is None or inner.type not in ("arrow_function", "function", "function_expression"):
            continue
        nm = field(inner, "name")
        name = nm.text.decode() if nm is not None else "Default"
        body = field(inner, "body")
        if not _is_component_fn(name, body):
            continue
        params = field(inner, "parameters")
        props, simple = _param_names(params)
        comp = _make_component(sf, name, inner, body, params, props, simple,
                               is_exported=True, is_default=True)
        comp.memoized = ctor.text.decode() == "memo"
        coms.append(comp)

    # variable declarator: const X = (...) => {...} / function
    for decl in find(root, "variable_declarator"):
        nm = field(decl, "name")
        val = field(decl, "value")
        if nm is None or val is None:
            continue
        name = nm.text.decode()
        memoized = False
        if val.type == "call_expression":
            # const X = memo(function X(){...}) / forwardRef(...)
            ctor = field(val, "function")
            if ctor is None or ctor.text.decode() not in ("memo", "forwardRef"):
                continue
            inner_args = field(val, "arguments")
            inner = named(inner_args)[0] if inner_args is not None and named(inner_args) else None
            if inner is None or inner.type not in ("arrow_function", "function", "function_expression"):
                continue
            memoized = ctor.text.decode() == "memo"
            val = inner
        if val.type not in ("arrow_function", "function", "function_expression"):
            continue
        body = field(val, "body")
        if not _is_component_fn(name, body):
            continue
        params = field(val, "parameters")
        props, simple = _param_names(params)
        comp = _make_component(sf, name, val, body, params, props, simple,
                               is_exported=_is_exported(decl), is_default=_is_default_export(decl))
        comp.memoized = memoized
        coms.append(comp)

    # dedup theo (name, line)
    seen: set[tuple[str, int]] = set()
    out = []
    for c in coms:
        key = (c.name, c.line)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def _is_exported(node) -> bool:
    n = node
    while n is not None:
        if n.type == "export_statement":
            return True
        n = n.parent
    return False


def _is_default_export(node) -> bool:
    n = node
    while n is not None:
        if n.type == "export_statement":
            return any(c.type == "default" for c in n.children)
        if n.type == "program":
            return False
        n = n.parent
    return False


def _make_component(sf, name, node, body, params, props, simple, is_exported, is_default) -> Component:
    c = Component(
        name=name, node=node, body=body, params=params, line=sf.line_of(node),
        is_exported=is_exported, is_default=is_default,
        typed=_has_type_annotation(params),
        prop_names=props, simple_param=simple,
    )
    c.state_setters = _useState_setters(c)
    c.effects = find_effects(sf, c)
    return c


def _has_type_annotation(params) -> bool:
    if params is None:
        return False
    for p in named(params):
        if p.type in ("required_parameter", "optional_parameter", "assignment_pattern",
                      "default_parameter"):
            t = field(p, "type")
            if t is not None:
                return True
    return False


def _useState_setters(comp: Component) -> set[str]:
    """Các setter (phần tử 2) của const [x, setX] = useState(...)."""
    setters: set[str] = set()
    for decl in find(comp.body, "lexical_declaration"):
        for decl_node in named(decl):
            if decl_node.type != "variable_declarator":
                continue
            name_node = field(decl_node, "name")
            val = field(decl_node, "value")
            if name_node is None or val is None:
                continue
            if val.type != "call_expression":
                continue
            fn = field(val, "function")
            if fn is None or fn.text.decode() not in ("useState", "useReducer"):
                continue
            if name_node.type == "array_pattern":
                items = [c for c in named(name_node) if c.type == "identifier"]
                if len(items) >= 2:
                    setters.add(items[1].text.decode())
    return setters


# ---------------------------------------------------------------------------
# Effects
# ---------------------------------------------------------------------------


def find_effects(sf: SourceFile, comp: Component) -> list[Effect]:
    effects: list[Effect] = []
    for call in find(comp.body, "call_expression"):
        fn = field(call, "function")
        if fn is None or fn.type != "identifier":
            continue
        kind = fn.text.decode()
        if kind not in HOOK_NAMES:
            continue
        args_node = field(call, "arguments")
        args = named(args_node) if args_node is not None else []
        callback = args[0] if args else None
        if callback is None or callback.type not in ("arrow_function", "function", "function_expression"):
            continue
        deps_node = args[1] if len(args) > 1 and args[1].type == "array" else None
        deps_names: list[str] = []
        if deps_node is not None:
            for c in named(deps_node):
                if c.type == "identifier":
                    deps_names.append(c.text.decode())
                else:
                    deps_names.append(sf.text_of(c).splitlines()[0].strip()[:40])
        body = field(callback, "body")
        has_cleanup = False
        is_async = _is_async_callback(sf, callback)
        if body is not None:
            has_cleanup = any(n.type == "return_statement" for n in body.children)
        effects.append(Effect(
            kind=kind, node=call, callback=callback, deps=deps_node,
            deps_names=deps_names, has_cleanup=has_cleanup, line=sf.line_of(call),
            is_async=is_async, body=body,
        ))
    effects.sort(key=lambda e: e.line)
    return effects


def _is_async_callback(sf: SourceFile, callback) -> bool:
    # async nằm trong text ngay trước formal_parameters / tên hàm
    head = sf.text_of(callback)
    return head.lstrip().startswith("async") or " async " in head[:60]


def effect_references(sf: SourceFile, comp: Component, effect: Effect) -> list[str]:
    """Các identifier được effect dùng tới mà khai báo trong scope của component."""
    # 1) mọi identifier bên trong callback
    used: set[str] = set()
    for n in walk(effect.callback):
        if n.type == "identifier":
            used.add(n.text.decode())

    # 2) trừ đi tên khai báo BÊN TRONG callback
    declared: set[str] = set()
    for n in walk(effect.callback):
        if n.type == "variable_declarator":
            first = n.named_children[0] if n.named_children else None
            if first is not None:
                if first.type == "identifier":
                    declared.add(first.text.decode())
                else:  # array_pattern / object_pattern
                    for ident in find(first, "identifier"):
                        declared.add(ident.text.decode())
        elif n.type in ("function", "function_declaration"):
            first = n.named_children[0] if n.named_children else None
            if first is not None and first.type == "identifier":
                declared.add(first.text.decode())
        elif n.type == "identifier" and n.parent is not None:
            pt = n.parent.type
            if pt in ("formal_parameter", "required_parameter", "optional_parameter", "parameter"):
                declared.add(n.text.decode())

    # 3) trừ import + globals + setter useState + tên component
    excluded = set(_GLOBALS) | set(comp.state_setters) | {comp.name}
    try:
        from .parser import import_names
        excluded |= set(import_names(sf.root))
    except Exception:
        pass

    refs = used - declared - excluded
    # giữ thứ tự xuất hiện trong source
    ordered: list[str] = []
    seen: set[str] = set()
    for n in walk(effect.callback):
        if n.type == "identifier":
            nm = n.text.decode()
            if nm in refs and nm not in seen:
                seen.add(nm)
                ordered.append(nm)
    return ordered


# ---------------------------------------------------------------------------
# JSX hardcoded values
# ---------------------------------------------------------------------------

_SKIP_ATTRS = {"key", "ref", "children"}


def find_hardcoded(sf: SourceFile, comp: Component) -> list[Hardcoded]:
    out: list[Hardcoded] = []
    for attr in find(comp.body, "jsx_attribute"):
        pname = attr.children[0] if attr.children else None
        if pname is None or pname.type != "property_identifier":
            continue
        attr_name = pname.text.decode()
        if attr_name in _SKIP_ATTRS:
            continue
        # giá trị: nút con cuối cùng
        val = attr.children[-1]
        if val.type == "string":
            inner = val.text.decode()
            out.append(Hardcoded(node=val, attr=attr_name, value=inner,
                                 kind="string", line=sf.line_of(val)))
        elif val.type == "jsx_expression":
            inner = named(val)
            if len(inner) == 1:
                v = inner[0]
                if v.type == "string":
                    out.append(Hardcoded(node=v, attr=attr_name, value=v.text.decode(),
                                         kind="string", line=sf.line_of(v)))
                elif v.type == "number":
                    out.append(Hardcoded(node=v, attr=attr_name, value=v.text.decode(),
                                         kind="number", line=sf.line_of(v)))
                elif v.type in ("true", "false"):
                    out.append(Hardcoded(node=v, attr=attr_name, value=v.text.decode(),
                                         kind="boolean", line=sf.line_of(v)))
    return out


def find_map_without_key(sf: SourceFile, comp: Component) -> list[dict]:
    """Các .map(...) trả về JSX thiếu thuộc tính key."""
    out = []
    for call in find(comp.body, "call_expression"):
        fn = field(call, "function")
        if fn is None or fn.type != "member_expression":
            continue
        prop = field(fn, "property")
        if prop is None or prop.text.decode() != "map":
            continue
        args_node = field(call, "arguments")
        args = named(args_node) if args_node is not None else []
        cb = None
        for a in args:
            if a.type in ("arrow_function", "function", "function_expression"):
                cb = a
                break
        if cb is None:
            continue
        # tìm jsx trả về
        ret = None
        if field(cb, "body") is not None:
            for r in find(cb, "return_statement"):
                v = field(r, "argument")
                if v is not None and v.type in ("jsx_element", "jsx_self_closing_element"):
                    ret = v
                    break
            if ret is None:
                # arrow body là expression: () => <div/>
                b = field(cb, "body")
                if b is not None and b.type in ("jsx_element", "jsx_self_closing_element"):
                    ret = b
        if ret is None:
            continue
        if ret.type == "jsx_self_closing_element":
            opening = ret
        else:
            openings = find(ret, "jsx_opening_element")
            if not openings:
                continue
            opening = openings[0]
        has_key = False
        for a in opening.children:
            if a.type == "jsx_attribute":
                p = a.children[0] if a.children else None
                if p is not None and p.text.decode() == "key":
                    has_key = True
        # tên biến map callback (để gợi ý key={x})
        param_name = None
        params = field(cb, "parameters")
        if params is not None:
            ids: list[str] = []
            for c in named(params):
                if c.type == "identifier":
                    ids.append(c.text.decode())
                elif c.type in ("required_parameter", "optional_parameter", "assignment_pattern"):
                    inner = [x for x in c.children if x.type == "identifier"]
                    if inner:
                        ids.append(inner[0].text.decode())
            if len(ids) == 1:
                param_name = ids[0]
        if not has_key:
            out.append({
                "node": call,
                "opening": opening,
                "line": sf.line_of(call),
                "param": param_name,
            })
    return out


def jsx_elements(comp: Component):
    return [n for n in walk(comp.body)
            if n.type in ("jsx_element", "jsx_self_closing_element")]
