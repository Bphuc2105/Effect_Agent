"""Bọc tree-sitter: parse JS/JSX/TS/TSX và các helper duyệt cây."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tree_sitter import Language, Parser, Node

try:
    import tree_sitter_javascript as _tsjs
    import tree_sitter_typescript as _tsts

    _JS = Language(_tsjs.language())
    _TS = Language(_tsts.language_typescript())
    _TSX = Language(_tsts.language_tsx())
    _HAVE_TREE_SITTER = True
except Exception:  # pragma: no cover - phụ thuộc cài đặt
    _JS = _TS = _TSX = None
    _HAVE_TREE_SITTER = False


@dataclass
class SourceFile:
    text: str
    path: str
    root: Node
    lang: str  # js | ts | tsx
    is_tsx: bool

    @property
    def has_error(self) -> bool:
        return bool(self.root.has_error)

    def line_of(self, node: Node) -> int:
        return node.start_point[0] + 1

    def text_of(self, node: Node) -> str:
        return self.text[node.start_byte : node.end_byte]


def _pick_lang(path: str):
    suf = Path(path).suffix.lower()
    if suf in (".jsx",):
        return ("js", _JS, False)
    if suf in (".ts",):
        return ("ts", _TS, False)
    if suf in (".tsx",):
        return ("tsx", _TSX, True)
    # mặc định: dùng grammar JS (parse được JSX)
    return ("js", _JS, False)


def parse_source(text: str, path: str = "<stdin>") -> SourceFile:
    if not _HAVE_TREE_SITTER:
        raise RuntimeError("tree-sitter chưa được cài (uv sync).")
    lang_name, lang, is_tsx = _pick_lang(path)
    parser = Parser(lang)
    tree = parser.parse(text.encode("utf-8"))
    return SourceFile(text=text, path=path, root=tree.root_node, lang=lang_name, is_tsx=is_tsx)


# ---------------------------------------------------------------------------
# Helper duyệt cây
# ---------------------------------------------------------------------------


def walk(node: Node):
    """Duyệt sau-trật tự (post-order) tất cả nút con."""
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        for c in reversed(cur.children):
            stack.append(c)


def find(node: Node, type_: str | tuple[str, ...]):
    """Trả về list tất cả nút có type khớp (kể cả node gốc)."""
    types = (type_,) if isinstance(type_, str) else type_
    out = []
    for n in walk(node):
        if n.type in types:
            out.append(n)
    return out


def field(node: Node, name: str) -> Node | None:
    try:
        return node.child_by_field_name(name)
    except Exception:
        return None


def named(node: Node):
    return node.named_children


def parent_map(root: Node) -> dict[Node, Node]:
    pm: dict[Node, Node] = {}
    for n in walk(root):
        for c in n.children:
            pm[c] = n
    return pm


def has_jsx(node: Node) -> bool:
    return any(n.type in ("jsx_element", "jsx_self_closing_element") for n in walk(node))


def import_names(root: Node) -> list[str]:
    """Các tên được import (default, named, namespace) từ mọi import_statement."""
    names: list[str] = []
    for imp in find(root, "import_statement"):
        for c in walk(imp):
            if c.type != "identifier":
                continue
            p = c.parent
            if p is None:
                continue
            if p.type == "import_specifier":
                # import { a as b } -> tên dùng trong file là 'b' (field name của specifier)
                local = field(p, "name")
                names.append((local or c).text.decode("utf-8"))
            elif p.type in ("import_clause", "namespace_import"):
                # import React from "react" / import * as x from "..."
                names.append(c.text.decode("utf-8"))
    # bỏ trùng, giữ thứ tự
    seen: set[str] = set()
    out = []
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out
