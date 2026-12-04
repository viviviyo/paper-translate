# paper-translate · 分段翻译 + 译文核验

> 玻尔高校挑战赛 · 郑大分站赛（第一期）赛题 01（阅读03｜文献翻译）参赛作品

翻译靠模型，**抓错靠脚本**。这个 Skill 把论文切成带页码锚点的语义段、锁定术语表里的统一译名，
再逐段核对译文有没有把数字、引用、否定和限定条件改掉。

## 为什么需要它

模型译得比脚本好，但它最容易犯的错恰是脚本最擅长的：

| 原文 | 常见坏译文 | 后果 |
| --- | --- | --- |
| `87.4%` | `87%` | 精度被悄悄改了 |
| `12.6 percentage points` | `12.6%` | 差 100 倍 |
| `may reduce` | `降低了` | 对冲变断言 |
| `not significant` | `显著` | 结论反了 |
| `[12]` | （消失） | 溯源断了 |

让模型自己检查自己等于没检查，所以分工是：**模型译，脚本验**。

## 用法（两段式）

```bash
pip install pymupdf

# 1. 切段
python scripts/run_case.py            # → /app/output/worksheet.md + segments.json

# 2. 把译文写进 /app/output/translations.json，形如 {"S02-P01": "译文…"}

# 3. 核验
python scripts/run_case.py            # → 完整的 result.json（逐段对照 + 问题清单）
```

只跑第 1 步就结束，`status` 会是 `partial`——没有译文就没有可验收的结果，不谎报 `ok`。

## 切段规则

不按行切。PDF 抽出来的是版式行（一行十几个词），按行翻只会得到断句残片。
这里先合并版式换行、还原连字符，再按句末标点切句，最后把相邻句合并到约 180 字以上的语义段。
段号 `S{章}-P{段}` 与原文一一对应，每段都带 `page`。

实测一篇 6 页双栏论文切成 **93 段**，中位长度 236 字符。

## 核验项

| 检查 | 判据 |
| --- | --- |
| 数值漂移 | 原文每个数字都要出现；译文不能多出原文没有的数字 |
| 引用保留 | `[12]`、`(Smith et al., 2020)` 不得被吞 |
| 否定语气 | 原文有否定而译文没有 → 报「否定消失」；次数减少也报 |
| 术语统一 | 命中术语表变体即报，并指出该用的标准译名 |
| 段落完整 | 缺译段号点名列出 |

术语表放 `/input/*glossary*.csv`，格式 `标准译名,变体1,变体2`。

## 输出

`result.json` 关键字段：`case_id` / `status` / `segments[]`（含 `seg_id`、`page`、`source`、`translation`、`issues`）/
`glossary` / `fidelity_issues` / `sources` / `stats` / `uncertainty`，并回抄 `output_contract` 的每个键。

## 自测

```bash
python tests/test_translate.py     # 24 项，全绿
```

覆盖：切段粒度（不能按行碎切）、段号唯一、逐句页码、拆行子标题回并、前置元数据不入段、
数值丢失/多出、引用丢失、否定消失、否定保留不误报、可能性限定丢失/保留、
术语变体命中与标准译名不误报、
干净译文零误报、无 PDF 诚实失败、缺译判 partial、契约回抄不改名。

## 目录

```
paper-translate/
├── SKILL.md
├── scripts/
│   ├── extract.py      PDF 解析内核（复用 paper-parse）
│   ├── verify.py       数值 / 引用 / 术语 比对器
│   └── run_case.py     两段式入口
├── assets/glossary_zh.csv
└── tests/
```

## 已知限制

- 只做核验，不做自动翻译——译文由调用方的模型生成；
- 术语表需要人工维护，未命中术语表的术语不做强制统一；
- 中译英方向的否定判据以英文否定词为准，反向翻译需另配词表。
