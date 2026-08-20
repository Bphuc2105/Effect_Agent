"""Sinh báo cáo Markdown (tiếng Việt): score, effects, issues, diff + code refactor.

Báo cáo luôn kèm sẵn unified diff (apply bằng `git apply` hoặc `patch -p1`)
và toàn bộ source đã refactor (khi có fix result hợp lệ).
"""

from __future__ import annotations

import difflib
import os
from datetime import datetime

from .parser import SourceFile
from .nodes import Component
from .rules import Issue
from .score import Score
from .fixes import FixResult

_SEV_ICON = {"error": "🔴", "warning": "🟡", "info": "🔵"}


def unified_diff(old: str, new: str, path: str) -> str:
    """Unified diff với prefix a/ b/ để `git apply` / `patch -p1` chạy được."""
    try:
        rel = os.path.relpath(path)
    except ValueError:
        rel = os.path.basename(path)
    lines_old = old.splitlines(keepends=True)
    lines_new = new.splitlines(keepends=True)
    diff = difflib.unified_diff(
        lines_old, lines_new,
        fromfile=f"a/{rel}", tofile=f"b/{rel}",
        lineterm="\n",
    )
    out = "".join(diff)
    return out


def _effects_rows(sf: SourceFile, comps: list[Component]) -> list[str]:
    rows: list[str] = []
    for c in comps:
        for e in c.effects:
            deps = ", ".join(e.deps_names) if e.deps_names else "(không khai báo)"
            rows.append(
                f"| {c.name} | {e.line} | `{e.kind}` | `{deps}` | "
                f"{'có' if e.has_cleanup else '—'} | {'⚠️ có' if e.is_async else '—'} | "
            )
    return rows


def _issues_rows(issues: list[Issue]) -> list[str]:
    rows = []
    for i in issues:
        rows.append(
            f"| {_SEV_ICON.get(i.severity, '')} {i.severity} | `{i.rule}` | {i.line} | {i.title} | "
        )
    return rows


def build_report_md(
    sf: SourceFile,
    comps: list[Component],
    issues: list[Issue],
    file_score: Score,
    per_comp: dict[str, Score],
    fix: FixResult | None = None,
    include_code: bool = True,
    title: str | None = None,
) -> str:
    name = title or (sf.path or "<source>")
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    md: list[str] = []
    md.append(f"# 📋 Effect Agent — Báo cáo: `{name}`")
    md.append("")
    md.append(f"_Tạo lúc {now} • ngôn ngữ: {sf.lang}{' • TSX' if sf.is_tsx else ''}_")
    md.append("")

    # --- trạng thái parse ---
    if sf.has_error:
        md.append("> ⚠️ **File có lỗi cú pháp** — kết quả phân tích chỉ mang tính tham khảo, "
                  "không sinh tự động sửa.")
        md.append("")

    # --- score ---
    md.append("## 🎯 Điểm Dynamic Component")
    md.append("")
    md.append(f"**{file_score.total}/100** — {file_score.verdict}")
    md.append("")
    if per_comp:
        md.append("| Component | Điểm | Kết luận |")
        md.append("|---|---|---|")
        for c in comps:
            s = per_comp.get(c.name)
            if s is None:
                continue
            md.append(f"| `{c.name}` (dòng {c.line}) | **{s.total}/100** | {s.verdict} |")
        md.append("")
        # breakdown của component thấp nhất
        worst = min(per_comp.values(), key=lambda s: s.total)
        wc = next(c for c in comps if per_comp.get(c.name) is worst)
        md.append(f"### Chi tiết `{wc.name}`")
        md.append("")
        md.append("| Khía cạnh | Điểm | Ghi chú |")
        md.append("|---|---|---|")
        for p in worst.parts:
            md.append(f"| {p.name} | {p.got}/{p.max} | {p.note} |")
        md.append("")

    # --- effects ---
    all_effects = [e for c in comps for e in c.effects]
    if all_effects:
        md.append("## ⚙️ Effects tìm thấy")
        md.append("")
        md.append("| Component | Dòng | Loại | Deps | Cleanup | Async |")
        md.append("|---|---|---|---|---|---|")
        md.extend(_effects_rows(sf, comps))
        md.append("")

    # --- issues ---
    n_err = sum(1 for i in issues if i.severity == "error")
    n_warn = sum(1 for i in issues if i.severity == "warning")
    n_info = sum(1 for i in issues if i.severity == "info")
    md.append("## 🚨 Vấn đề")
    md.append("")
    md.append(f"Tổng: **{len(issues)}** (🔴 {n_err} error • 🟡 {n_warn} warning • 🔵 {n_info} info)")
    md.append("")
    if issues:
        md.append("| Mức | Rule | Dòng | Mô tả |")
        md.append("|---|---|---|---|")
        md.extend(_issues_rows(issues))
        md.append("")
        md.append("### Gợi ý sửa (theo từng vấn đề)")
        md.append("")
        for i in issues:
            md.append(f"- **`{i.rule}`** (dòng {i.line}): {i.detail}")
            if i.fix_hint:
                md.append(f"  - 💡 {i.fix_hint}")
            if i.fixable and fix is not None and not sf.has_error:
                md.append("  - 🤖 *đã có auto-fix trong patch bên dưới*")
        md.append("")
    else:
        md.append("✅ Không phát hiện vấn đề.")
        md.append("")

    # --- fix / patch ---
    if sf.has_error:
        md.append("## 🔧 Patch tự động")
        md.append("")
        md.append("_Bỏ qua — file không parse được._")
        md.append("")
    elif fix is None:
        md.append("## 🔧 Patch tự động")
        md.append("")
        md.append("_Chưa chạy auto-fix (chỉ xem score)._")
        md.append("")
    else:
        md.append("## 🔧 Patch tự động")
        md.append("")
        if not fix.edits:
            md.append("_Không có gì cần sửa tự động._")
            md.append("")
        else:
            md.append(f"**{len(fix.edits)} edit** đã sinh sẵn:")
            md.append("")
            for e in fix.edits:
                md.append(f"- {e.label}")
            md.append("")
            if fix.skipped:
                md.append("**Bỏ qua (cần xử lý thủ công):**")
                md.append("")
                for s in fix.skipped:
                    md.append(f"- {s}")
                md.append("")

            # kiểm tra lại source sau fix
            from .parser import parse_source
            from . import nodes as _nodes, rules as _rules, score as _score
            sf2 = parse_source(fix.source, sf.path)
            if sf2.has_error:
                md.append("> ⚠️ Source sau fix **không parse được** — hãy xem patch thủ công, "
                          "đừng áp dụng tự động.")
                md.append("")
            else:
                comps2 = _nodes.find_components(sf2)
                issues2 = _rules.run_rules(sf2, comps2)
                s2, _ = _score.score_file(sf2, comps2, issues2)
                n_err2 = sum(1 for i in issues2 if i.severity == "error")
                n_warn2 = sum(1 for i in issues2 if i.severity == "warning")
                md.append(f"Kiểm tra lại sau fix: parse **OK** • điểm "
                          f"**{file_score.total} → {s2.total}/100** • còn "
                          f"🔴 {n_err2} error, 🟡 {n_warn2} warning.")
                md.append("")

            md.append("### Unified diff")
            md.append("")
            md.append("```diff")
            md.append(unified_diff(sf.text, fix.source, name).rstrip("\n"))
            md.append("```")
            md.append("")
            md.append("_Áp dụng: `git apply bao-cao.patch` (lưu phần trên ra file) hoặc dùng "
                      "kết quả của lệnh `effect-agent fix`._")
            md.append("")

            if include_code:
                md.append("### Source đã refactor (toàn bộ)")
                md.append("")
                lang = "tsx" if sf.is_tsx else "jsx"
                md.append(f"```{lang}")
                md.append(fix.source.rstrip("\n"))
                md.append("```")
                md.append("")

    md.append("---")
    md.append("*Effect Agent — phân tích tĩnh React effect bằng AST (tree-sitter), "
              "không dùng LLM.*")
    md.append("")
    return "\n".join(md)


def default_report_path(source_path: str) -> str:
    """<stem>.effect-report.md cạnh file nguồn."""
    base = os.path.basename(source_path)
    stem = base.split(".")[0] if "." in base else base
    return f"{stem}.effect-report.md"
