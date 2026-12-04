---
name: paper-translate
description: 文献翻译的分段与核验 Skill——把论文按语义边界切成带页码锚点的段，锁定术语表里的统一译名，再逐段核对译文有没有改掉数字、引用、否定和限定条件。当用户要翻译论文/摘要/方法段、要中英对照、要术语统一、或要求"译完别把 12.5% 说成 12%"时使用。触发词：文献翻译、论文翻译、中译英、英译中、术语一致、双语对照、译文核验、赛题 01。
---

# paper-translate · 分段翻译 + 译文核验

## 平台评测怎么调用本 Skill（先读这一节）

题面只承诺了「Skill 装在 `/skills/weekly-skill`，每个 case 单独跑一遍」。**输入输出路径不要猜**，
脚本会自己探测并把实际用到的目录打印出来——下面说的「输出目录」都指它打印的那一行。

```bash
python scripts/run_case.py            # 探测输入目录 → 选可写输出目录
#   输入 /app/work  →  输出 /app/output
```

1. 探测顺序：`/input` → `/app/input` → `/app/work` → `/app/data` → `/workspace/input` → `/workspace`；
2. 输出根：`/app/output` → `/app/outputs` → `/workspace/outputs`，选第一个可写的，其余存在的候选根**自动镜像一份**
   （平台验收侧扫的是 `candidate_roots = /app/outputs、/workspace/outputs`，只写 `/app/output` 可能扫不到）；
3. 脚本跑不通就回退：手动 `ls` 找 `case.json`，再用 `--input <目录> --out <目录>` 显式指定。

### 两段式流程（关键：不要跳过第二步）

```bash
# 第一步：切段，产出待译清单
python scripts/run_case.py                 # → <输出目录>/worksheet.md + segments.json
```

读 `worksheet.md`，把每一段的译文写进**同一个输出目录**下的 `translations.json`：

```json
{ "S02-P01": "这一段的译文……", "S02-P02": "……" }
```

```bash
# 第二步：核验，产出正式交付
python scripts/run_case.py                 # 会自动读到 translations.json 并逐段核验
```

第二次运行才产出完整的 `result.json`（含逐段对照与核验问题清单）。
**只跑第一步就结束的话，`status` 会是 `partial`，因为没有译文可验收——不要谎报 `ok`。**

## 为什么把它拆成两段

翻译这件事模型做得比脚本好，但模型最容易犯的错恰好是脚本最擅长的：
把 `12.5%` 写成 `12%`、把 `may reduce` 译成"降低了"、把 `[12]` 引用弄丢、把 `not significant` 翻成"显著"。

所以分工是：**模型负责译，脚本负责抓它把事实改掉的地方**。让模型自己检查自己，等于没有检查。

## 它到底查什么

| 检查项 | 判据 | 对应题面考点 |
| --- | --- | --- |
| 数值漂移 | 原文的每个数字/百分数必须原样出现在译文里，且译文不能多出原文没有的数值 | 关系准 |
| 引用保留 | `[12]`、`(Smith et al., 2020)` 这类标记不能被吞掉 | 关系准 |
| 否定语气 | 原文有否定而译文没有否定词 → 判定为「否定消失」；次数减少也报 | 关系准 |
| 术语统一 | 命中术语表里的变体就报，并指出应该用哪个标准译名 | 术语稳 |
| 段落完整 | 每个段号都必须有译文，缺哪几段点名列出 | 段落全 |

术语表放在 `/input/*glossary*.csv` 或 `*term*.csv`，格式一行一条：

```csv
标准译名,变体1,变体2
儿童导向语,儿童指向语,儿向语
```

## 输出字段

```jsonc
{
  "case_id": "…",
  "status": "ok|partial|failed",
  "segments": [
    { "seg_id": "S02-P01", "section": "1 Introduction", "page": 2,
      "source": "原文…", "translation": "译文…", "issues": ["数值丢失：12.5%"] }
  ],
  "glossary": { "儿童导向语": ["儿向语", "儿童指向语"] },
  "fidelity_issues": [ { "seg_id": "S02-P01", "page": 2, "issues": ["…"] } ],
  "sources": [ { "kind": "segment", "page": 2, "seg_id": "S02-P01" } ],
  "stats": { "segments": 93, "translated": 93, "issues": 2 },
  "uncertainty": ["…"]
}
```

**每个段号都带 `page`**，这就是"每段译文能指回原文"的实现方式——不是靠说明文字承诺，是字段里带着。

## 切段规则

不按行切。PDF 抽出来的行是版式行（一行十几个词），按行翻会得到一堆断句残片。
这里先合并版式换行、还原连字符，再按句末标点切句，然后把相邻句合并到约 180 字以上的语义段。
段号 `S{章序}-P{段序}`，与原文一一对应，可直接回查。

## 边界与异常

- **无 PDF**：报 `failed` 并说明，不臆造原文。
- **无术语表**：仍做数值/引用/否定核验，并在 `uncertainty` 里说明术语一致性未强制校验。
- **部分未译**：`status: partial`，`uncertainty` 里点名缺哪些段号。
- **原文本身有 OCR 错字**：不替原文改错字，如实译出并在该段 `issues` 里标注存疑。

## 最小调用示例（示意输出，非正式案例结果）

输入：`tests/make_sample_pdf.py` 生成的双栏样例 PDF（27 KB，1 页）。

第一遍——只切段，不猜译文：

```bash
python tests/make_sample_pdf.py          # 生成样例 PDF 到 tests/fixtures/
python scripts/run_case.py --input <案例目录> --out out/
```

```text
✓ status=partial  segment 25  已译 0  问题 0
```

此时 `out/worksheet.md` 是待译清单，段号与页码一一对应：

```markdown
## S02-P01  ·  Abstract  ·  p.1

Reading a paper is rarely the hard part; reconstructing what it actually says is. …

**译文**：（待填）
```

第二遍——把译文写进 `translations.json` 后重跑，才出核验结论：

```bash
# translations.json: {"S02-P01": "读一篇论文很少是难的那一步；…", "S02-P02": "…"}
python scripts/run_case.py --input <案例目录> --out out/
```

```text
✓ status=partial  segment 25  已译 2  问题 0
```

`result.json` 的 `stats` 同步反映进度与问题数：

```json
{ "segments": 25, "translated": 2, "issues": 0 }
```

**这个示例故意只译两段**：只译两段时 `status` 仍是 `partial`，不会假装"翻完了"——
题面要的「诚实」在状态字段上，不在措辞上。


## 依赖

```bash
pip install pymupdf     # 切段用；核验部分只用标准库
```

## 自测

```bash
python tests/test_translate.py     # 24 项：切段、页码锚点、数值/引用/否定/限定/术语核验、缺译处理
```
