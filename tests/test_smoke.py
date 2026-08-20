"""Smoke test — chạy: `uv run python tests/test_smoke.py`

Kiểm tra toàn bộ pipeline: parse → rules → score → fixes → report → CLI exit codes.
Không cần pytest.
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from effect_agent.parser import parse_source
from effect_agent import nodes, rules, score as score_mod, fixes, report as report_mod
from effect_agent.cli import main as cli_main

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COUNTER = os.path.join(ROOT, "examples", "Counter.tsx")
WIDGET = os.path.join(ROOT, "examples", "Widget.jsx")

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name} {detail}")


def rules_of(issues) -> set[str]:
    return {i.rule for i in issues}


print("== 1. Parse Counter.tsx (file 'xấu' mẫu) ==")
sf = parse_source(open(COUNTER, encoding="utf-8").read(), COUNTER)
check("parse không lỗi", not sf.has_error)
check("nhận diện TSX", sf.is_tsx)

comps = nodes.find_components(sf)
check("tìm thấy component Counter", any(c.name == "Counter" for c in comps))
counter = next(c for c in comps if c.name == "Counter")
check("tìm thấy 2 effects", len(counter.effects) == 2)

issues = rules.run_rules(sf, comps)
got = rules_of(issues)
for expected in ("EFFECT_MISSING_DEPS", "EFFECT_NO_CLEANUP", "EFFECT_ASYNC",
                 "EFFECT_INCOMPLETE_DEPS", "RENDER_SIDE_EFFECT",
                 "JSX_HARDCODED", "MISSING_KEY", "PROPS_UNTYPED"):
    check(f"rule {expected}", expected in got)

file_score, per = score_mod.score_file(sf, comps, issues)
check("điểm thấp (< 60)", file_score.total < 60, f"got {file_score.total}")

print("== 2. Auto-fix Counter ==")
fix = fixes.apply_fixes(sf, comps, issues, extract_props=True, add_memo=False)
sf2 = parse_source(fix.source, COUNTER)
check("source sau fix parse OK", not sf2.has_error)

comps2 = nodes.find_components(sf2)
issues2 = rules.run_rules(sf2, comps2)
got2 = rules_of(issues2)
for gone in ("EFFECT_MISSING_DEPS", "EFFECT_NO_CLEANUP", "EFFECT_INCOMPLETE_DEPS",
             "JSX_HARDCODED", "MISSING_KEY"):
    check(f"{gone} đã hết", gone not in got2, f"con lại: {got2}")
# async + render side effect là 'chỉ báo cáo' → vẫn còn, đúng thiết kế
check("EFFECT_ASYNC còn (report-only)", "EFFECT_ASYNC" in got2)
check("RENDER_SIDE_EFFECT còn (report-only)", "RENDER_SIDE_EFFECT" in got2)

s2, _ = score_mod.score_file(sf2, comps2, issues2)
check("điểm tăng", s2.total > file_score.total, f"{file_score.total} -> {s2.total}")
check("điểm sau fix >= 60", s2.total >= 60, f"got {s2.total}")
check("có interface CounterProps", "interface CounterProps" in fix.source)
check("thêm key vào map", "key={it}" in fix.source)
check("cleanup clearInterval", "clearInterval(id)" in fix.source)

print("== 3. Report Markdown ==")
md = report_mod.build_report_md(sf, comps, issues, file_score, per, fix=fix)
for frag in ("# 📋 Effect Agent", "## 🎯 Điểm Dynamic Component",
             "## ⚙️ Effects tìm thấy", "## 🚨 Vấn đề",
             "### Unified diff", "```diff", "### Source đã refactor"):
    check(f"report có '{frag}'", frag in md)
check("diff có prefix a/ b/", "a/examples/Counter.tsx" in md and "b/examples/Counter.tsx" in md)

print("== 4. Widget.jsx + memo ==")
sfw = parse_source(open(WIDGET, encoding="utf-8").read(), WIDGET)
check("parse Widget OK", not sfw.has_error)
cw = nodes.find_components(sfw)
iw = rules.run_rules(sfw, cw)
fw = fixes.apply_fixes(sfw, cw, iw, extract_props=False, add_memo=True)
check("bọc memo(", "Widget = memo(()" in fw.source)
n_react_imports = fw.source.count('from "react"')
check("import react gộp (1 dòng)", n_react_imports == 1, f"got {n_react_imports}")
sfc = parse_source(fw.source, WIDGET)
check("source sau memo parse OK", not sfc.has_error)
check("memoized được nhận diện lại",
      any(c.memoized for c in nodes.find_components(sfc)))

print("== 5. File parse lỗi ==")
with tempfile.NamedTemporaryFile("w", suffix=".tsx", delete=False) as f:
    f.write("export function Bad( { return <div>;")
    bad = f.name
sfb = parse_source(open(bad, encoding="utf-8").read(), bad)
check("has_error = True", sfb.has_error)
os.unlink(bad)

print("== 6. CLI exit codes ==")


def bad_file(path: str) -> str:
    p = os.path.join(tempfile.gettempdir(), "smoke-bad.tsx")
    with open(p, "w", encoding="utf-8") as f:
        f.write("export function Bad( { return <div>;")
    return p


code = cli_main(["analyze", COUNTER, "--report",
                 os.path.join(tempfile.gettempdir(), "smoke-counter.md")])
check("analyze Counter → exit 1 (còn error)", code == 1, f"got {code}")
code = cli_main(["analyze", bad_file(COUNTER)])
check("analyze file hỏng → exit 2", code == 2, f"got {code}")
code = cli_main(["score", WIDGET])
check("score Widget → exit 1 (còn error rule)", code == 1, f"got {code}")

print()
print(f"KẾT QUẢ: {PASS} ✅ / {FAIL} ❌")
sys.exit(1 if FAIL else 0)
