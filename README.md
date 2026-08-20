# 🕵️ Effect Agent

**Giám sát các effect trong component React, phát hiện vấn đề, chấm điểm "dynamic component", và tự động sinh bản refactor (kèm diff/patch sẵn).**

Phân tích **tĩnh bằng AST (tree-sitter)** — chạy offline, **không dùng LLM**, kết quả ổn định 100% cho cùng một input.

```
source.tsx ──► parse (AST) ──► rules ──► score 0-100 ──► auto-fix (span-edit)
                                                          │
                                                    báo cáo .md
                                                    + unified diff (git apply)
                                                    + source đã refactor
```

---

## Khi nào dùng?

Bạn có một component React "chết" — hardcode, thiếu deps, không cleanup — và muốn biết:
- **Nó dynamic đến mức nào?** → điểm 0–100 theo 5 khía cạnh.
- **Có những bug/anti-pattern nào?** → deps thiếu, leak timer/listener, side effect trong render, async effect, thiếu `key`, props chưa type…
- **Sửa thế nào để thành dynamic component?** → agent **tự sửa phần an toàn** (deps, cleanup, key, trích props thành interface) và **gợi ý phần cần bàn tay người** (effect async, side effect render, effect dài).

---

## Cài đặt

Cần [uv](https://docs.astral.sh/uv/).

```bash
cd Effect_Agent
uv sync            # tạo .venv + cài dependencies
```

Dùng lệnh:

```bash
uv run effect-agent --help
```

---

## Sử dụng

Ba lệnh:

| Lệnh | Làm gì | Ghi file? |
|---|---|---|
| `analyze <file...>` | Báo cáo `.md` đầy đủ + **preview** các auto-fix + điểm dự kiến sau fix | báo cáo `.md` |
| `fix <file...>` | Áp dụng auto-fix, **ghi file đã refactor** + báo cáo diff | file `.fixed.*` + báo cáo `.md` |
| `score <file...>` | Chỉ xem điểm 5 khía cạnh (không sinh fix) | không |

### Ví dụ

```bash
# Báo cáo + preview patch (không sửa file nguồn)
uv run effect-agent analyze examples/Counter.tsx

# Sửa thật: sinh Counter.fixed.tsx + báo cáo diff
uv run effect-agent fix examples/Counter.tsx

# Tùy chọn auto-fix:
#   --no-extract-props : không tự trích JSX hardcode thành props
#   --memo             : bọc thêm React.memo
#   --in-place         : ghi đè thẳng file nguồn (thay vì .fixed)
uv run effect-agent fix examples/Counter.tsx --memo

# Chỉ chấm điểm
uv run effect-agent score examples/Widget.jsx
```

Chạy được nhiều file một lúc: `uv run effect-agent analyze a.tsx b.jsx c.tsx`.

### Exit code (để gắn vào CI)

| Code | Ý nghĩa |
|---|---|
| `0` | Không có lỗi nào |
| `1` | Còn ít nhất 1 **error** |
| `2` | File không parse được (lỗi cú pháp) |

---

## Điểm "Dynamic Component" (0–100)

Mỗi component được chấm 5 khía cạnh, điểm file = điểm component thấp nhất:

| Khía cạnh | Max | Đo gì |
|---|---|---|
| **Effect health** | 30 | deps đầy đủ, có cleanup, không async-effect, effect không quá dài |
| **Render purity** | 20 | render không gọi side effect (I/O, setState ngoài event…) |
| **Prop-driven** | 25 | nhận props, dùng props, không hardcode giá trị |
| **Props contract** | 15 | props có type (TSX) + có giá trị mặc định |
| **Reusability** | 10 | được export + bọc `memo` |

Kết luận:

| Điểm | Kết luận |
|---|---|
| ≥ 85 | ✅ Dynamic component chuẩn — tái sử dụng được ngay |
| ≥ 60 | ⚠️ Gần đạt — cần chỉnh vài điểm |
| < 60 | ❌ Chưa dynamic — cần refactor đáng kể |

---

## Các quy tắc phát hiện

| Rule | Mức | Có auto-fix? |
|---|---|---|
| `EFFECT_MISSING_DEPS` | 🔴 error | ✅ thêm dependency array |
| `EFFECT_INCOMPLETE_DEPS` | 🟡 warning | ✅ bổ sung deps thiếu |
| `EFFECT_NO_CLEANUP` | 🟡 warning | ✅ thêm `return () => …` (timer + `addEventListener`) |
| `MISSING_KEY` | 🟡 warning | ✅ thêm `key={…}` trong `.map()` |
| `JSX_HARDCODED` | 🔵 info | ✅ trích thành props (+ interface nếu TSX) |
| `EFFECT_ASYNC` | 🟡 warning | ❌ chỉ gợi ý (viết lại async an toàn) |
| `RENDER_SIDE_EFFECT` | 🔴 error | ❌ chỉ gợi ý (chuyển vào effect/event) |
| `PROPS_UNTYPED` | 🔵 info | ✅ (kèm khi trích props, TSX) |
| `EFFECT_UNSTABLE_DEPS` | 🟡 warning | ❌ chỉ gợi ý (function/obj trong deps) |
| `EFFECT_TOO_LONG` | 🔵 info | ❌ chỉ gợi ý (tách effect) |
| `NO_PROPS` | 🔵 info | ❌ chỉ gợi ý |
| `CLASS_COMPONENT` | 🔵 info | ❌ chỉ gợi ý (chuyển function) |

> **Nguyên tắc an toàn:** agent chỉ tự sửa những thay đổi **không đổi hành vi** (bổ sung deps, thêm cleanup, thêm `key`, parameterize JSX). Những chỗ cần hiểu ý đồ nghiệp vụ (effect async, side effect trong render) thì **chỉ báo cáo + gợi ý**, không tự động sửa — để không phá app.

---

## Cấu trúc repo

```
Effect_Agent/
├── src/effect_agent/
│   ├── parser.py      # parse .js/.jsx/.ts/.tsx bằng tree-sitter
│   ├── nodes.py       # tách Component / Effect / prop / hardcoded từ AST
│   ├── rules.py       # 12 quy tắc phát hiện vấn đề
│   ├── score.py       # chấm điểm 5 khía cạnh
│   ├── fixes.py       # sinh + áp dụng span-edit (auto-fix an toàn)
│   ├── report.py      # báo cáo Markdown + unified diff
│   └── cli.py         # CLI (analyze / fix / score), rich
├── examples/
│   ├── Counter.tsx    # component "xấu" mẫu (nhiều lỗi)
│   └── Widget.jsx     # component "xấu" mẫu (JS)
└── tests/
    └── test_smoke.py  # smoke test toàn bộ pipeline (không cần pytest)
```

---

## Kiểm thử

```bash
uv run python tests/test_smoke.py
```

Chạy parse → rules → score → fixes → report → CLI, kiểm tra điểm tăng sau fix, source sau fix vẫn parse được, và exit code đúng.

---

## Giới hạn

- Phân tích **tĩnh**: không chạy code, không chạy test. Một số pattern (closure phức tạp, spread, destructuring sâu) có thể bị bỏ sót hoặc báo không chính xác.
- Auto-fix chỉ giới hạn các thay đổi an toàn nêu trên; phần còn lại là gợi ý để bạn tự sửa.
- Hỗ trợ component dạng **function** và **arrow**; **class component** chỉ được đánh dấu, không phân tích sâu.
- Không kiểm tra runtime — hãy chạy lại unit test / build sau khi áp dụng patch.

---

*Mọi thứ đều là phân tích tĩnh — kết quả bạn thấy hôm nay sẽ giống hệt hôm sau, cùng một input.*
