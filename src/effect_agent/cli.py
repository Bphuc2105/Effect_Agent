"""CLI — Effect Agent: giám sát effect trong component React + đề xuất sửa thành dynamic component.

Lệnh:
  effect-agent analyze <file...>   báo cáo Markdown + preview patch (mặc định bật auto-fix)
  effect-agent fix <file...>       ghi file đã refactor + báo cáo diff
  effect-agent score <file...>     chỉ xem điểm (không sinh fix)

Exit code: 0 = không có error • 1 = còn error • 2 = lỗi parse.
"""

from __future__ import annotations

import argparse
import os
import sys

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich import box

from .parser import parse_source
from . import nodes, rules, score as score_mod, fixes, report as report_mod

console = Console()
err_console = Console(stderr=True)

_SEV_STYLE = {"error": "bold red", "warning": "yellow", "info": "cyan"}
_SCORE_STYLE = {85: "bold green", 60: "yellow", 0: "bold red"}


def _score_style(total: int) -> str:
    for th in (85, 60, 0):
        if total >= th:
            return _SCORE_STYLE[th]
    return "white"


def _print_issues(issues: list[rules.Issue], title: str = "Vấn đề tìm thấy") -> None:
    if not issues:
        console.print("[bold green]✅ Không có vấn đề nào.[/bold green]")
        return
    t = Table(box=box.SIMPLE_HEAVY, show_lines=False,
              title=title, title_style="bold", expand=False)
    t.add_column("Mức", width=8)
    t.add_column("Rule", style="bold", no_wrap=True)
    t.add_column("Dòng", justify="right")
    t.add_column("Nội dung")
    for i in issues:
        t.add_row(f"[{_SEV_STYLE[i.severity]}]{i.severity}[/{_SEV_STYLE[i.severity]}]",
                  i.rule, str(i.line), i.title)
    console.print(t)


def _print_score(file_score: score_mod.Score, per_comp: dict[str, score_mod.Score],
                 comps: list[nodes.Component]) -> None:
    style = _score_style(file_score.total)
    console.print(Panel(
        f"[{style}]Điểm file: {file_score.total}/100[/{style}]\n"
        f"[dim]{file_score.verdict}[/dim]",
        title="🎯 Dynamic Component Score", border_style=style,
    ))
    if len(per_comp) > 1 or (per_comp and comps):
        t = Table(box=box.SIMPLE, expand=False, show_header=True)
        t.add_column("Component")
        t.add_column("Dòng", justify="right")
        t.add_column("Điểm", justify="right")
        t.add_column("Chi tiết 5 khía cạnh", style="dim")
        for c in comps:
            s = per_comp.get(c.name)
            if s is None:
                continue
            t.add_row(f"[bold]{c.name}[/bold]", str(c.line),
                      f"[{_score_style(s.total)}]{s.total}/100[/{_score_style(s.total)}]",
                      " • ".join(f"{p.name} {p.got}/{p.max}" for p in s.parts))
        console.print(t)


def _print_fix_preview(fix: fixes.FixResult) -> None:
    if not fix.edits:
        console.print("[dim]Không có auto-fix nào áp dụng được.[/dim]")
        return
    t = Table(box=box.SIMPLE, expand=False,
              title=f"🤖 Auto-fix preview ({len(fix.edits)} edit)", title_style="bold")
    t.add_column("#", justify="right", style="dim")
    t.add_column("Thao tác")
    for n, e in enumerate(fix.edits, 1):
        t.add_row(str(n), e.label)
    console.print(t)
    for s in fix.skipped:
        console.print(f"  [yellow]⚠ bỏ qua:[/yellow] {s}")


def _exit_code(has_parse_error: bool, issues: list[rules.Issue]) -> int:
    if has_parse_error:
        return 2
    return 1 if any(i.severity == "error" for i in issues) else 0


def _load(path: str):
    """Đọc file + parse. Trả về (SourceFile | None, lỗi đọc)."""
    if not os.path.exists(path):
        err_console.print(f"[bold red]✗ Không tìm thấy file:[/bold red] {path}")
        return None, "missing"
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return parse_source(text, path), None


def _analyze_one(path: str, compute_fix: bool, report_path: str | None,
                 extract_props: bool, add_memo: bool) -> int:
    console.print(Panel(f"[bold]{path}[/bold]", border_style="blue", expand=False))
    sf, err = _load(path)
    if sf is None:
        return 2
    if sf.has_error:
        err_console.print("  [bold red]✗ Lỗi cú pháp — file không parse được, "
                          "bỏ qua phân tích chi tiết.[/bold red]")
        out = report_path or os.path.join(os.path.dirname(path) or ".",
                                          report_mod.default_report_path(path))
        md = report_mod.build_report_md(sf, [], [],
                                        score_mod.Score(total=0,
                                                        verdict=score_mod.VERDICTS[-1][1],
                                                        parts=[]),
                                        {}, fix=None)
        with open(out, "w", encoding="utf-8") as f:
            f.write(md)
        console.print(f"  [green]📄 Báo cáo:[/green] [bold]{out}[/bold]")
        return 2

    comps = nodes.find_components(sf)
    if not comps:
        console.print("  [yellow]⚠ Không tìm thấy component React nào trong file.[/yellow]")
        issues: list[rules.Issue] = []
        file_score = score_mod.Score(total=0, verdict=score_mod.VERDICTS[-1][1], parts=[])
        per_comp: dict[str, score_mod.Score] = {}
    else:
        issues = rules.run_rules(sf, comps)
        file_score, per_comp = score_mod.score_file(sf, comps, issues)

    _print_score(file_score, per_comp, comps)
    _print_issues(issues)

    fix: fixes.FixResult | None = None
    if compute_fix and not sf.has_error:
        fix = fixes.apply_fixes(sf, comps, issues,
                                extract_props=extract_props, add_memo=add_memo)
        if fix and fix.edits:
            _print_fix_preview(fix)
            s2 = _rescore(fix.source, path)
            if s2 is not None:
                style = _score_style(s2)
                console.print(f"  [dim]Điểm sau fix dự kiến: "
                              f"{file_score.total} → [{style}]{s2}/100[/{style}][/dim]")

    out = report_path or os.path.join(os.path.dirname(path) or ".",
                                      report_mod.default_report_path(path))
    md = report_mod.build_report_md(sf, comps, issues, file_score, per_comp,
                                    fix=fix, include_code=fix is not None)
    with open(out, "w", encoding="utf-8") as f:
        f.write(md)
    console.print(f"  [green]📄 Báo cáo:[/green] [bold]{out}[/bold]")
    return _exit_code(sf.has_error, issues)


def _rescore(text: str, path: str):
    sf2 = parse_source(text, path)
    if sf2.has_error:
        return None
    comps2 = nodes.find_components(sf2)
    issues2 = rules.run_rules(sf2, comps2)
    s2, _ = score_mod.score_file(sf2, comps2, issues2)
    return s2.total


def _fix_one(path: str, out_path: str | None, in_place: bool, report_path: str | None,
             extract_props: bool, add_memo: bool) -> int:
    console.print(Panel(f"[bold]{path}[/bold]", border_style="blue", expand=False))
    sf, err = _load(path)
    if sf is None:
        return 2
    if sf.has_error:
        err_console.print("  [bold red]✗ Lỗi cú pháp — không thể sinh bản refactor.[/bold red]")
        return 2

    comps = nodes.find_components(sf)
    issues = rules.run_rules(sf, comps)
    file_score, per_comp = score_mod.score_file(sf, comps, issues)

    fix = fixes.apply_fixes(sf, comps, issues,
                            extract_props=extract_props, add_memo=add_memo)
    if fix.edits:
        _print_fix_preview(fix)
    else:
        console.print("  [dim]Không có auto-fix nào — file giữ nguyên.[/dim]")

    sf2 = parse_source(fix.source, path)
    if sf2.has_error:
        err_console.print("  [bold red]✗ Source sau fix không parse được — KHÔNG ghi file.[/bold red]")
        return 1

    comps2 = nodes.find_components(sf2)
    issues2 = rules.run_rules(sf2, comps2)
    s2, per2 = score_mod.score_file(sf2, comps2, issues2)
    style = _score_style(s2.total)
    console.print(f"  [bold]Điểm:[/bold] {file_score.total} → [{style}]{s2.total}/100[/{style}]")
    _print_issues(issues2, title="Vấn đề còn lại sau fix")

    # ghi file đã refactor
    stem = os.path.basename(path).rsplit(".", 1)[0] if "." in os.path.basename(path) \
        else os.path.basename(path)
    ext = os.path.basename(path)[len(stem):] if "." in os.path.basename(path) else ""
    target = out_path or (path if in_place
                          else os.path.join(os.path.dirname(path) or ".",
                                            f"{stem}.fixed{ext or '.tsx'}"))
    with open(target, "w", encoding="utf-8") as f:
        f.write(fix.source)
    console.print(f"  [green]📝 Đã ghi file refactor:[/green] [bold]{target}[/bold]")

    rp = report_path or os.path.join(os.path.dirname(path) or ".",
                                     report_mod.default_report_path(path))
    md = report_mod.build_report_md(sf, comps, issues, file_score, per_comp,
                                    fix=fix, include_code=False)
    with open(rp, "w", encoding="utf-8") as f:
        f.write(md)
    console.print(f"  [green]📄 Báo cáo:[/green] [bold]{rp}[/bold]")
    return _exit_code(False, issues2)


def _score_one(path: str) -> int:
    console.print(Panel(f"[bold]{path}[/bold]", border_style="blue", expand=False))
    sf, err = _load(path)
    if sf is None:
        return 2
    if sf.has_error:
        err_console.print("  [bold red]✗ Lỗi cú pháp — không chấm được điểm.[/bold red]")
        return 2
    comps = nodes.find_components(sf)
    if not comps:
        console.print("  [yellow]⚠ Không tìm thấy component React nào.[/yellow]")
        return 0
    issues = rules.run_rules(sf, comps)
    file_score, per_comp = score_mod.score_file(sf, comps, issues)
    _print_score(file_score, per_comp, comps)
    _print_issues(issues)
    return _exit_code(False, issues)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="effect-agent",
        description="Giám sát React effect + hướng dẫn biến component thành dynamic component "
                    "(phân tích tĩnh AST, không LLM).",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_common(p, with_fix_flags=True):
        p.add_argument("files", nargs="+", help="File .jsx/.tsx/.js/.ts cần phân tích")
        if with_fix_flags:
            g = p.add_argument_group("Tùy chọn auto-fix")
            g.add_argument("--no-extract-props", action="store_true",
                           help="Không tự động trích JSX hardcode thành props")
            g.add_argument("--memo", action="store_true",
                           help="Bọc component bằng React.memo")

    p_an = sub.add_parser("analyze", help="Báo cáo Markdown + preview patch")
    add_common(p_an)
    p_an.add_argument("--no-fix", action="store_true",
                      help="Chỉ báo cáo, không tính auto-fix")
    p_an.add_argument("--report", help="Đường dẫn file báo cáo .md (mặc định cạnh file nguồn)")

    p_fx = sub.add_parser("fix", help="Ghi file đã refactor + báo cáo diff")
    add_common(p_fx)
    p_fx.add_argument("--out", help="Đường dẫn file refactor (mặc định <stem>.fixed.<ext>)")
    p_fx.add_argument("--in-place", action="store_true", help="Ghi đè thẳng vào file nguồn")
    p_fx.add_argument("--report", help="Đường dẫn file báo cáo .md")

    p_sc = sub.add_parser("score", help="Chỉ xem điểm 5 khía cạnh")
    p_sc.add_argument("files", nargs="+")

    args = ap.parse_args(argv)

    worst = 0
    if args.cmd == "analyze":
        for path in args.files:
            code = _analyze_one(
                path, compute_fix=not args.no_fix, report_path=args.report,
                extract_props=not args.no_extract_props, add_memo=args.memo,
            )
            worst = max(worst, code)
    elif args.cmd == "fix":
        for path in args.files:
            code = _fix_one(
                path, out_path=args.out, in_place=args.in_place,
                report_path=args.report,
                extract_props=not args.no_extract_props, add_memo=args.memo,
            )
            worst = max(worst, code)
    else:  # score
        for path in args.files:
            code = _score_one(path)
            worst = max(worst, code)
    return worst


if __name__ == "__main__":
    sys.exit(main())
