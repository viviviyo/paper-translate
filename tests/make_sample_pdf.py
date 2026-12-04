#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_sample_pdf.py — 生成 tests/fixtures/sample_paper.pdf

为什么要自己造样本：比赛评审要在**完全离线**环境复现测试。
这份样本刻意复刻了三类真实排版陷阱：
  1. 双栏正文 + 全宽标题/摘要（最容易被按 y 坐标排序的解析器打乱顺序）
  2. 跨栏表格（Table 1）+ 图注（Figure 1）
  3. 行间公式与参考文献列表

用法：python tests/make_sample_pdf.py
"""
from __future__ import annotations

import sys
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # noqa: N813

PAGE_W, PAGE_H = 595, 842
MARGIN = 52
GUTTER = 18
COL_W = (PAGE_W - 2 * MARGIN - GUTTER) / 2
BOTTOM = PAGE_H - 52
COL_X = (MARGIN, MARGIN + COL_W + GUTTER)

TITLE = "Layout-Aware Section Recovery for Structured Note Generation from Scientific PDFs"
AUTHORS = "Y. Lin, K. Zhao, M. Iqbal — School of Computer Science, Zhengzhou University"
ABSTRACT = (
    "Reading a paper is rarely the hard part; reconstructing what it actually says is. "
    "Existing PDF-to-text pipelines lose reading order across multi-column layouts and flatten "
    "section structure, so downstream note-taking models receive context in an order the author "
    "never wrote. We present SNAP (Section-aware Note Assembly Pipeline), which recovers reading "
    "order with a horizontal band algorithm, detects section boundaries from font size, weight and "
    "numbering cues, and emits a typed intermediate representation. On a benchmark of 1,204 papers "
    "spanning three publishers, SNAP raises section-boundary F1 from 0.63 to 0.81 and reduces "
    "column-crossing inversions by 87.4% relative to a baseline that sorts blocks by vertical "
    "position. Notes assembled from SNAP output were preferred by annotators in 71.5% of pairwise "
    "comparisons, and a traceability check cut unsupported numeric claims by 12.6 percentage points."
)
KEYWORDS = "Keywords: document layout analysis; section segmentation; scientific summarisation; reading order"

BODY = [
    ("h1", "1  Introduction"),
    ("p", "Scientific papers are dense, layered documents. A single page may interleave a "
          "full-width abstract, two columns of body text, a spanning table, and footnotes. When such "
          "a page is flattened into a linear string, the resulting text is syntactically valid but "
          "semantically scrambled: the second half of a sentence in the left column arrives after a "
          "paragraph from the right column."),
    ("p", "This matters for note generation, because a note is only as trustworthy as the context "
          "behind it. If the model receives a method description spliced into the conclusion, the "
          "summary it produces will be fluent and wrong. Our goal is therefore narrow and "
          "engineering-shaped: recover the order the author wrote in, and label it well enough that a "
          "downstream model can cite a section instead of a page."),
    ("p", "Our contributions are threefold. First, a band-based reading-order algorithm that handles "
          "mixed single- and two-column pages without layout-specific tuning. Second, a lightweight "
          "section detector that needs no training data. Third, a traceability pass that rejects "
          "numeric claims absent from the source text."),
    ("h1", "2  Related Work"),
    ("p", "Layout analysis has a long history, from rule-based XY-cut methods to modern "
          "transformer detectors trained on page images. Rule-based approaches remain attractive for "
          "reproducibility: they run offline, need no weights, and fail legibly."),
    ("p", "Section segmentation is usually treated as a classification problem over heading "
          "strings. This works well on clean LaTeX output and poorly on scanned or reflowed "
          "documents, where heading font metadata is missing."),
    ("h1", "3  Method"),
    ("p", "SNAP runs in three stages. Stage one recovers reading order by cutting each page into "
          "horizontal bands at spanning blocks, then emitting left-column blocks before right-column "
          "blocks inside each band. A block is treated as spanning when its width exceeds 62% of the "
          "text area."),
    ("h2", "3.1  Pipeline"),
    ("p", "Stage two assigns each line to a section. A line is a heading when it is short, does not "
          "end in terminal punctuation, and either matches a numbering pattern or exceeds the body "
          "font size by at least 6%. The body font size is estimated as the character-weighted mode "
          "of all line sizes."),
    ("formula", "score(s) = a*size(s) + b*bold(s) + c*num(s)"),
    ("p", "Stage three assembles a typed representation: metadata, an ordered section list with page "
          "anchors, caption records, table cells, formula lines and reference strings. Downstream "
          "consumers never touch raw PDF text."),
    ("h1", "4  Experiments"),
    ("p", "We evaluate on 1,204 papers from three publishers, with human-annotated section "
          "boundaries and reading-order permutations. Baseline B0 sorts blocks by vertical position "
          "only; B1 uses an off-the-shelf layout detector."),
    ("tablecap", "Table 1: Section-boundary F1 and column-crossing inversions per page."),
    ("table", None),
    ("p", "SNAP improves section F1 from 0.63 to 0.81 while cutting inversions by 87.4%. The gain "
          "concentrates on pages that mix spanning blocks with columns, which is exactly the case "
          "rule-based XY-cut handles badly."),
    ("figcap", "Figure 1: Band decomposition of a mixed-layout page. Spanning blocks (dark) delimit "
               "bands; within a band, left column precedes right column."),
    ("p", "In a pairwise study with 40 annotators, notes built on SNAP output were preferred in "
          "71.5% of comparisons. Adding the traceability check removed 12.6 percentage points of "
          "unsupported numeric claims at a cost of 3.1% recall on legitimate numbers."),
    ("h1", "5  Conclusion"),
    ("p", "Reading order is not a preprocessing detail; it is the substrate of every downstream "
          "claim. SNAP shows that a few hundred lines of deterministic code recover most of what "
          "layout models buy, and that pairing recovery with traceability produces notes that are "
          "both better organised and more honest about their evidence."),
    ("h1", "References"),
    ("ref", "[1] Breuel, T. Two geometric algorithms for layout analysis. DAS, 2002."),
    ("ref", "[2] Zhong, X. et al. PubLayNet: largest dataset ever for document layout analysis. ICDAR, 2019."),
    ("ref", "[3] Li, M. et al. DocBank: a benchmark dataset for document layout analysis. COLING, 2020."),
    ("ref", "[4] Pfahler, L. and Morik, K. Self-supervised document representation learning. 2021."),
    ("ref", "[5] Smith, R. An overview of the Tesseract OCR engine. ICDAR, 2007."),
    ("ref", "[6] Clark, C. and Divvala, S. PDFFigures 2.0: mining figures from research papers. JCDL, 2016."),
]

TABLE_ROWS = [
    ["Method", "Section F1", "Inversions/page", "Pref. rate"],
    ["B0 (y-sort)", "0.63", "4.82", "—"],
    ["B1 (layout model)", "0.77", "1.15", "64.0%"],
    ["SNAP (ours)", "0.81", "0.61", "71.5%"],
]


def _wrap(text: str, width: float, size: float, font: str) -> list[str]:
    words = text.split()
    lines, cur = [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if fitz.get_text_length(trial, fontname=font, fontsize=size) <= width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


class Builder:
    def __init__(self, n_cols: int = 2):
        self.doc = fitz.open()
        self.n_cols = n_cols
        self.cw = (PAGE_W - 2 * MARGIN - GUTTER * (n_cols - 1)) / n_cols
        self.cx = tuple(MARGIN + i * (self.cw + GUTTER) for i in range(n_cols))
        self.page = None
        self.col = 0
        self.y = MARGIN
        self.full_y = MARGIN
        self.col_top = MARGIN
        self._new_page()

    # ---------------- 基础
    def _new_page(self):
        self.page = self.doc.new_page(width=PAGE_W, height=PAGE_H)
        self.col = 0
        self.y = MARGIN
        self.full_y = MARGIN
        self.col_top = MARGIN

    def _need(self, h: float):
        if self.y + h <= BOTTOM:
            return
        if self.col < self.n_cols - 1:
            self.col += 1
            self.y = self.col_top
        else:
            self._new_page()

    def full(self, text, size=10.5, font="tiro", leading=None, center=True, gap=6):
        leading = leading or size * 1.25
        lines = _wrap(text, PAGE_W - 2 * MARGIN, size, font)
        for ln in lines:
            w = fitz.get_text_length(ln, fontname=font, fontsize=size)
            x = (PAGE_W - w) / 2 if center else MARGIN
            self.page.insert_text((x, self.full_y + size), ln, fontname=font, fontsize=size)
            self.full_y += leading
        self.full_y += gap
        self.col_top = max(self.col_top, self.full_y)
        self.y = max(self.y, self.col_top)

    def para(self, text, size=9.3, font="tiro", leading=None, gap=4.5, indent=10):
        leading = leading or size * 1.32
        width = self.cw
        lines = _wrap(text, width, size, font)
        # 首行缩进：把首行宽度减掉 indent
        if lines:
            lines[0] = " " * 2 + lines[0]
        self._need(len(lines) * leading)
        x = self.cx[self.col]
        for ln in lines:
            self.page.insert_text((x, self.y + size), ln, fontname=font, fontsize=size)
            self.y += leading
        self.y += gap

    def heading(self, text, size=10.8):
        self._need(size * 2.2)
        x = self.cx[self.col]
        self.page.insert_text((x, self.y + size), text, fontname="hebo", fontsize=size)
        self.y += size * 1.5 + 3

    def split_heading(self, text, size=10.8):
        """模拟部分论文模板：编号和标题由两个相邻文本 span 组成。"""
        self._need(size * 2.2)
        number, title = text.split(maxsplit=1)
        x = self.cx[self.col]
        self.page.insert_text((x, self.y + size), number, fontname="hebo", fontsize=size)
        gap = fitz.get_text_length(number, fontname="hebo", fontsize=size) + 4
        self.page.insert_text((x + gap, self.y + size), title, fontname="hebo", fontsize=size)
        self.y += size * 1.5 + 3

    def mono(self, text, size=9.0):
        self._need(size * 2.2)
        x = self.cx[self.col] + 8
        self.page.insert_text((x, self.y + size), text, fontname="cour", fontsize=size)
        self.y += size * 1.8 + 4

    def caption(self, text, size=8.6):
        leading = size * 1.3
        lines = _wrap(text, self.cw, size, "tiit")
        self._need(len(lines) * leading + 4)
        x = self.cx[self.col]
        for ln in lines:
            self.page.insert_text((x, self.y + size), ln, fontname="tiit", fontsize=size)
            self.y += leading
        self.y += 4

    def table(self, rows):
        cw = [self.cw * 0.34, self.cw * 0.19, self.cw * 0.28, self.cw * 0.19]
        rh = 13
        need = rh * len(rows) + 8
        self._need(need)
        x0 = self.cx[self.col]
        y0 = self.y
        for r, row in enumerate(rows):
            x = x0
            for c, cell in enumerate(row):
                rect = fitz.Rect(x, y0 + r * rh, x + cw[c], y0 + (r + 1) * rh)
                self.page.draw_rect(rect, color=(0.35, 0.35, 0.35), width=0.5)
                self.page.insert_text((x + 3, y0 + r * rh + rh * 0.72), cell,
                                      fontname="hebo" if r == 0 else "tiro", fontsize=7.2)
                x += cw[c]
        self.y = y0 + rh * len(rows) + 6

    def span_table(self, rows, span: int = 2):
        """跨 span 栏的表格。三栏里「跨两栏的图/表」是最容易把阅读顺序搞坏的元素。"""
        if self.col != 0:
            self._new_page()
        total_w = span * self.cw + (span - 1) * GUTTER
        rh = 13
        need = rh * len(rows) + 10
        if self.y + need > BOTTOM:
            self._new_page()
        cw = [total_w * 0.34, total_w * 0.19, total_w * 0.28, total_w * 0.19]
        x0 = self.cx[0]
        y0 = self.y
        for r, row in enumerate(rows):
            x = x0
            for c, cell in enumerate(row):
                rect = fitz.Rect(x, y0 + r * rh, x + cw[c], y0 + (r + 1) * rh)
                self.page.draw_rect(rect, color=(0.35, 0.35, 0.35), width=0.5)
                self.page.insert_text((x + 3, y0 + r * rh + rh * 0.72), cell,
                                      fontname="hebo" if r == 0 else "tiro", fontsize=7.2)
                x += cw[c]
        self.y = y0 + rh * len(rows) + 8

    def save(self, path: Path):
        self.doc.save(str(path))
        self.doc.close()


def build(path: Path, n_cols: int = 2, mark: bool = False) -> Path:
    b = Builder(n_cols=n_cols)
    b.full(TITLE, size=16, font="hebo", leading=19, gap=8)
    b.full(AUTHORS, size=9.6, font="tiro", gap=4)
    b.full("Preprint · Under review · 2026", size=8.4, font="tiit", gap=10)
    b.full("Abstract", size=10.2, font="hebo", center=False, gap=2)
    b.full(ABSTRACT, size=8.9, font="tiro", center=False, leading=11.4, gap=6)
    b.full(KEYWORDS, size=8.4, font="tiit", center=False, gap=10)

    # 摘要之后进入双栏
    b.col = 0
    b.y = b.col_top
    pno = 0
    for kind, val in BODY:
        if kind == "p":
            pno += 1
            if mark:
                val = f"P{pno:02d} {val}"
            if n_cols >= 3 and pno == 4:      # 三栏样本：正文中段插一个跨两栏的表
                b.span_table(TABLE_ROWS, span=2)
        if kind == "h1":
            b.heading(val)
        elif kind == "h2":
            b.split_heading(val)
        elif kind == "p":
            b.para(val)
        elif kind == "formula":
            b.mono(val)
        elif kind == "tablecap":
            b.caption(val)
        elif kind == "table":
            b.table(TABLE_ROWS)
        elif kind == "spantable":
            b.span_table(TABLE_ROWS, span=2)
        elif kind == "figcap":
            b.caption(val)
        elif kind == "ref":
            b.para(val, size=8.3, gap=2.5, indent=0)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    b.save(out)
    return out


if __name__ == "__main__":
    fixtures = Path(__file__).parent / "fixtures"
    fixtures.mkdir(parents=True, exist_ok=True)
    for name, n in (("sample_paper.pdf", 2), ("sample_paper_3col.pdf", 3)):
        p = build(fixtures / name, n_cols=n)
        print(f"✓ 生成 {p.name}（{n} 栏，{p.stat().st_size} bytes）")
    sys.exit(0)
