#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract.py — 把 PDF 论文解析成「可被 LLM 安全消费」的结构化中间件。

解决三类排版灾难：
  1. 双栏/多栏交叉：按水平「带(band)」切分，带内先左栏后右栏，还原真实阅读顺序
  2. 分节靠猜：用字号 + 字重 + 编号模式三重启发式识别章节标题，输出 section 树
  3. 图表公式丢失：单独收集 caption / 表格 / 公式块，附页码锚点

输出（写入 -o 目录）：
  <stem>.extract.json   完整结构，供 compose / lint / 下游程序消费
  <stem>.extract.md     人读全文（按阅读顺序、带 [p.N] 锚点）
  <stem>.digest.md      按章节切块的精简版，供 LLM 逐节填写笔记

用法：
  python extract.py paper.pdf -o out/
  python extract.py a.pdf b.pdf -o out/          # 批量
  python extract.py papers/ -o out/ --recursive  # 整个目录
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
from pathlib import Path

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24
except ImportError:  # pragma: no cover
    import fitz  # noqa: N813

# ---------------------------------------------------------------- 常量

HEAD_PATTERNS = [
    r"^\d+(\.\d+)*\.?\s+\S",                      # 1  2.1  3.2.1
    r"^(abstract|摘\s*要)\b",
    r"^(introduction|引言|绪论|前\s*言)\b",
    r"^(related\s+work|background|文献综述|相关工作|研究背景)\b",
    r"^(method(s|ology)?|approach|proposed|方法|模型|算法)\b",
    r"^(experiment(s|al)?(\s+(setup|result(s)?|evaluation))?|实验|结果)\b",
    r"^(evaluation|结果与分析|实验设置)\b",
    r"^(discussion|讨论)\b",
    r"^(conclusion(s)?(\s+and\s+future\s+work)?|总结|结论|结语)\b",
    r"^(reference(s)?|bibliography|参考文献)\b",
    r"^(acknowledg(e)?ments?|致\s*谢)\b",
    r"^(appendix|附录)\b",
]
HEAD_RE = re.compile("|".join(HEAD_PATTERNS), re.I)

CAPTION_RE = re.compile(
    r"^\s*(图|表|figure|fig\.?|table|algorithm|算法|scheme)\s*"
    r"([0-9]+|[IVX]+)\s*[.:：、]?\s*",
    re.I,
)
REF_ENTRY_RE = re.compile(r"^\s*(\[\d+\]|\d+\.\s)")

NORM_SECTION = {
    "abstract": "abstract", "摘要": "abstract",
    "introduction": "introduction", "引言": "introduction", "绪论": "introduction", "前言": "introduction",
    "related work": "related_work", "background": "related_work",
    # 同义写法：Related Research / Prior Work / Literature Review 都很常见
    "related research": "related_work", "related studies": "related_work",
    "related works": "related_work", "prior work": "related_work",
    "prior research": "related_work", "previous work": "related_work",
    "literature review": "related_work", "background work": "related_work",
    "文献综述": "related_work", "相关工作": "related_work", "研究背景": "related_work",
    "method": "method", "methods": "method", "methodology": "method", "approach": "method",
    "proposed": "method", "方法": "method", "模型": "method", "算法": "method",
    "experiment": "experiment", "experiments": "experiment", "实验": "experiment",
    "results": "experiment", "结果": "experiment", "evaluation": "experiment",
    # "QRA Tests" / "Testing" 这类写法承担的也是评估节
    "test": "experiment", "tests": "experiment", "testing": "experiment",
    "empirical study": "experiment", "empirical evaluation": "experiment",
    "discussion": "discussion", "讨论": "discussion",
    # 真实论文常不按教科书命名：Study Setup / Study Evaluation / Annotation Task…
    "setup": "experiment", "experimental setup": "experiment", "settings": "experiment",
    "study": "experiment", "case study": "experiment", "user study": "experiment",
    "task": "method", "tasks": "method", "annotation": "method", "framework": "method",
    "implementation": "method", "architecture": "method", "model": "method",
    "construction": "method", "pipeline": "method", "approach": "method",
    "analysis": "discussion", "analyses": "discussion", "ablation": "experiment",
    "ablation study": "experiment", "main results": "experiment", "results and analysis": "experiment",
    "conclusion": "conclusion", "conclusions": "conclusion",
    "总结": "conclusion", "结论": "conclusion", "结语": "conclusion",
    "references": "references", "reference": "references",
    "bibliography": "references", "参考文献": "references",
    "acknowledgments": "acknowledgments", "acknowledgements": "acknowledgments", "致谢": "acknowledgments",
    "appendix": "appendix", "附录": "appendix",
}

# 笔记必须覆盖的核心小节（lint 会检查）
CORE_SECTIONS = ["abstract", "introduction", "method", "experiment", "conclusion"]


# ---------------------------------------------------------------- 工具

def _line_text(line: dict) -> str:
    return "".join(s.get("text", "") for s in line.get("spans", []))


def _block_text(block: dict) -> str:
    return _clean(" ".join(_line_text(line) for line in block.get("lines", [])))


def _line_size(line: dict) -> float:
    sizes = [(s.get("size", 0), len(s.get("text", ""))) for s in line.get("spans", []) if s.get("text", "").strip()]
    if not sizes:
        return 0.0
    total = sum(n for _, n in sizes) or 1
    return sum(sz * n for sz, n in sizes) / total


def _line_bold(line: dict) -> float:
    """返回加粗字符占比（0~1）。PyMuPDF: flag bit 4 = bold, 16 = serif。"""
    tot = bold = 0
    for s in line.get("spans", []):
        t = s.get("text", "")
        n = len(t.strip())
        if not n:
            continue
        tot += n
        if s.get("flags", 0) & 16 or s.get("flags", 0) & 2:
            bold += n
    return bold / tot if tot else 0.0


def _clean(text: str) -> str:
    # 中文 PDF 常带零宽字符与不换行空格，不清掉会让 endswith("。") 之类的判断失效
    text = text.replace("\u00ad", "")
    for ch in ("\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00a0"):
        text = text.replace(ch, " ")
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def _is_page_furniture(text: str, x0: float, y0: float, x1: float, y1: float,
                       page_width: float, page_height: float) -> bool:
    """识别页边距中的页码、会议页脚等非正文行。"""
    if y1 <= page_height * 0.9 and y0 >= page_height * 0.06:
        return False
    if (re.fullmatch(r"\d{1,3}", text)
            and y0 >= page_height * 0.88
            and abs((x0 + x1) / 2 - page_width / 2) <= page_width * 0.08):
        return True
    if y1 >= page_height * 0.9 and len(text) <= 180:
        return bool(re.search(
            r"proceedings|association for computational linguistics|"
            r"conference on|pages?\s+\d|copyright|©|all rights reserved|"
            r"\b(?:january|february|march|april|may|june|july|august|"
            r"september|october|november|december)\b",
            text, re.I,
        ))
    return False


def _aligned_table_rows(block: dict) -> list[list[str]]:
    """按右边界列锚点还原无框线、短单元格组成的文本型表格。"""
    items = []
    for line in block.get("lines", []):
        text = _clean(_line_text(line))
        if text:
            items.append((text, *line["bbox"]))
    if len(items) < 4:
        return []

    clusters: list[list[float]] = []
    for _, _, _, x1, _ in sorted(items, key=lambda item: item[3]):
        if clusters and abs(x1 - sum(clusters[-1]) / len(clusters[-1])) <= 2.5:
            clusters[-1].append(x1)
        else:
            clusters.append([x1])
    anchors = [sum(cluster) / len(cluster) for cluster in clusters
               if len(cluster) >= 3]
    if not 3 <= len(anchors) <= 8:
        return []
    anchors.sort()

    y_groups: list[list[tuple[str, float, float, float, float]]] = []
    for item in sorted(items, key=lambda item: item[2]):
        if y_groups and abs(item[2] - y_groups[-1][0][2]) <= 1.2:
            y_groups[-1].append(item)
        else:
            y_groups.append([item])

    rows: list[list[str]] = []
    for group in y_groups:
        cells = [""] * len(anchors)
        segments = sorted(group, key=lambda item: item[1])
        if len(segments) == 1:
            cells[0] = segments[0][0]
            rows.append(cells)
            continue
        for text, _, _, x1, _ in segments:
            idx = min(range(len(anchors)), key=lambda i: abs(anchors[i] - x1))
            cells[idx] = f"{cells[idx]} {text}".strip()
        rows.append(cells)

    nonempty = sum(bool(cell) for row in rows for cell in row)
    return rows if nonempty >= max(8, int(len(rows) * len(anchors) * 0.25)) else []


def dehyphenate(text: str) -> str:
    """英文 PDF 折行断词：stel-\\nlar → stellar。只在小写字母之间处理，避免误伤 "state-of-the-art"。"""
    return re.sub(r"(?<=[a-z])-\n(?=[a-z])", "", text)


# 标题的「中心名词」在末尾：QRA Tests / Intrinsic Evaluation / Error Analysis。
# 只认纯英文多词标题的末词，避免中文里 "模型" 出现在任意位置都命中。
LAST_WORD_KEYS = {
    "test": "experiment", "tests": "experiment", "testing": "experiment",
    "experiment": "experiment", "experiments": "experiment",
    "evaluation": "experiment", "evaluations": "experiment",
    "result": "experiment", "results": "experiment",
    "setup": "experiment", "settings": "experiment", "ablation": "experiment",
    "study": "experiment", "studies": "experiment",
    "analysis": "discussion", "analyses": "discussion", "discussion": "discussion",
    "conclusion": "conclusion", "conclusions": "conclusion",
    "method": "method", "methods": "method", "methodology": "method",
    "approach": "method", "approaches": "method",
    "implementation": "method", "architecture": "method", "framework": "method",
    "task": "method", "tasks": "method", "pipeline": "method",
    "references": "references", "bibliography": "references",
    "acknowledgments": "acknowledgments", "acknowledgements": "acknowledgments",
    "appendix": "appendix", "appendixes": "appendix",
}


def norm_key(name: str) -> str:
    n = re.sub(r"^\d+(\.\d+)*\.?\s*", "", name)
    n = re.sub(r"[^\w\u4e00-\u9fff ]", " ", n).strip().lower()
    n = re.sub(r"\s+", " ", n)
    return n


def canonical_section(name: str) -> str:
    k = norm_key(name)
    if k in NORM_SECTION:
        return NORM_SECTION[k]
    # 允许 "methods and materials" 这类后缀扩展，但扩展只许很短。
    # 否则中文里 "模型比作一个天赋异禀的婴儿……" 会命中 "模型" → method。
    # 后缀连接词要够宽：Experiments for Metric Assessment / Evaluation on X /
    # Results in Low-resource Settings 都是同一节的不同说法。
    LINK = ("and ", "of ", "&", "for ", "on ", "in ", "with ", "via ", "to ",
            "under ", "toward ", "towards ", "across ", "at ", "from ",
            "与", "和", "及", "的")
    for pat in sorted(NORM_SECTION, key=len, reverse=True):
        if k.startswith(pat):
            rest = k[len(pat):].strip()
            if not rest or (len(rest) <= 26 and len(rest.split()) <= 4
                            and rest.startswith(LINK)):
                return NORM_SECTION[pat]
    # 末词（中心名词）兜底：QRA Tests / Intrinsic Evaluation / Error Analysis
    if k.isascii() and len(k.split()) >= 2:
        hit = LAST_WORD_KEYS.get(k.split()[-1])
        if hit:
            return hit
    return "other"


def describe_unlabeled_body(sections: list[dict]) -> list[str]:
    """列出「正文区里没归类的顶级小节」，只报告，不改判。

    试过用「最大正文块」猜 method：综述会把 "Damaging Content" 猜成方法，
    把评估节 "QRA Tests" 猜成方法——错标比留空更糟，会直接污染笔记正文。
    所以这里只把线索交给下游，由写笔记的人（或模型）判断。
    """
    can = [s["canonical"] for s in sections]
    try:
        i0 = can.index("introduction")
    except ValueError:
        return []
    tail = ("discussion", "conclusion", "acknowledgments", "references", "appendix")
    i1 = len(sections)
    for j in range(i0 + 1, len(can)):
        if can[j] in tail:
            i1 = j
            break
    return [f"{s['heading']} (p.{s['page_start']}–{s['page_end']})"
            for s in sections[i0 + 1:i1]
            if s["canonical"] == "other" and s["level"] <= 1
            and s.get("n_words", 0) >= 80]


def looks_like_heading(text: str, size: float, body_size: float, bold: float) -> bool:
    """章节标题判定：编号模式 / 章节名短标题 / 更大更粗的短行，三者取一。

    真实文档（试卷、讲义、说明书）里大量 "1. xxxxx。" 的编号列表行，
    所以编号规则必须自带长度与标点约束，不能无条件成立。
    """
    t = text.strip()
    if not t or len(t) > 110:
        return False
    # 明显小于正文的行（表格单元、脚注、图注）一律不算标题
    if size < body_size * 0.9:
        return False
    if t.endswith((".", "。", ";", "；", ",", "，", ":", "：", "?", "？", "!", "！")):
        return False
    # 行内出现句末标点 → 这是句子被硬折行，不是标题
    if "。" in t or "？" in t or "！" in t:
        return False
    # 中文标题几乎不会带逗号；带逗号的多半是折行的正文/题项
    if ("，" in t or "；" in t) and re.search(r"[\u4e00-\u9fff]", t):
        return False
    words = t.split()
    if len(words) > 8:
        return False
    if CAPTION_RE.match(t):     # 图注/表注不是标题
        return False
    # 项目符号行、小写开头行：都是正文（"• Comprehensive review…" "outlook on future…"）
    if t[0] in "•·–—*·" or (t[0].islower() and re.match(r"[a-z]", t)):
        return False
    # 作者脚注/通讯作者行：带 § † ‡ 的短行
    if re.search(r"[§†‡]", t):
        return False
    # 贡献列表：论文引言常见 "1. We build X, the first …" "2. Our model …"
    if re.match(r"^[\d.\s]+(?:We|Our|It|This|These|They|There|Here|In this|"
                r"Moreover|Furthermore|Additionally|However|First|Second|Third)\b", t):
        return False
    digits = sum(c.isdigit() for c in t)
    if digits > len(t) * 0.5:
        return False
    # 去掉编号和空白后，至少要有 2 个实字，避免 "5 分""45 元" 被判成标题
    body_chars = re.sub(r"^[\d.\s、()（）]+", "", t)
    if len(re.sub(r"\s", "", body_chars)) < 2:
        return False

    numbered = bool(re.match(r"^\d{1,2}(?:\.\d+)*\.?\s+(?=[A-Z\u4e00-\u9fff])", t))
    if numbered:
        # 编号标题通常很短、且不含逗号；带逗号的多半是「发现列表」
        # （"3. Interestingly, on PR-pass, harnessing …"）
        rest = re.sub(r"^\d{1,2}(?:\.\d+)*\.?\s+", "", t)
        if "," in rest or len(rest.split()) > 6:
            return False
        return len(t) <= 60
    kw = canonical_section(t) != "other"
    big = size >= body_size * 1.06
    thick = bold >= 0.5
    if kw and len(words) <= 6 and (big or thick or len(t) <= 40):
        return True
    if big and thick and len(words) <= 8:
        return True
    return False


# ---------------------------------------------------------------- 阅读顺序

def _detect_columns(blocks: list[dict], xs0: float, xs1: float,
                    text_width: float) -> tuple[list[float], list[float]]:
    """找栏间空白（gutter），返回各栏分界线的 x。支持 1–5 栏。

    试过两种做法，第一种不成立：把窄块投影到 x 轴找零覆盖区间——居中的作者行、
    页脚横跨 gutter，投影上那片空白就没了，双栏页会退化成 y 排序（实测两栏样本
    直接串行）。所以改成两步：

      1. 聚类「块左边界 x0」得到各栏的起点（居中行只会贡献 1 个块，被频次门槛滤掉）；
      2. 对每个起点，实测该栏块的最右 x1，分界线取「本栏右边界」与「下一栏起点」的中点。

    返回 (分界线, 各栏起点)；空表示按单栏处理。起点要和分界线一起返回，因为
    「块落在区间内」不足以判定它属于该栏——页首居中的作者行会正好落进中间那栏。
    """
    # 太窄的块（页码、脚注编号、行内小标签）左边界不具代表性，不参与聚类
    usable = [b for b in blocks
              if (b["bbox"][2] - b["bbox"][0]) >= text_width * 0.12]
    if len(usable) < 4:
        return [], []

    groups: list[list[tuple[float, int]]] = []
    for x, c in sorted((round(b["bbox"][0], 1), 1) for b in usable):
        if groups and x - groups[-1][-1][0] <= 4:
            groups[-1].append((x, c))
        else:
            groups.append([(x, c)])

    need = max(2, int(len(usable) * 0.12))
    starts: list[float] = []
    for g in groups:
        total = sum(c for _, c in g)
        if total >= need:
            starts.append(sum(x * c for x, c in g) / total)

    # 悬挂缩进的续行（参考文献条目第二行起）会自己聚成一个小簇，距本栏起点 8–12pt。
    # 不合并就会把它当成「另一栏」，栏间距算出负数，整个分栏判定直接放弃——
    # 结果就是两栏逐行串在一起。窄于此阈值的簇一律并到左邻（取更左的 x 作起点）。
    merge_tol = max(10.0, text_width * 0.05)
    merged: list[float] = []
    for x in sorted(starts):
        if merged and x - merged[-1] < merge_tol:
            merged[-1] = min(merged[-1], x)
        else:
            merged.append(x)
    starts = merged

    if not (2 <= len(starts) <= 5):
        return [], []

    bounds: list[float] = []
    for i, s in enumerate(starts[:-1]):
        nxt = starts[i + 1]
        # 量本栏右边界时排除「伸到下一栏甚至整页宽」的块（跨栏标题/大图），
        # 否则最大 x1 会是版心右缘，栏间距直接被算成负的。
        col = [b for b in blocks
               if abs(b["bbox"][0] - s) <= 12 and b["bbox"][2] < nxt - 1]
        if not col:
            return [], []
        right = max(b["bbox"][2] for b in col)
        if nxt - right < 1.5:          # 两栏之间没有真正的空白，不是分栏
            return [], []
        bounds.append((right + nxt) / 2)
    return bounds, starts


def order_page_blocks(page) -> list[dict]:
    """把一页的文本块排成真实阅读顺序（1 / 2 / 3 栏及混排都走同一套逻辑）。

    栏数不写死：先用窄块的 x 投影找 gutter，gutter 之间的区间就是一栏；
    再用「跨栏块切水平带 + 带内自左向右、栏内自上而下」排序。
    """
    d = page.get_text("dict")
    blocks = [b for b in d.get("blocks", []) if b.get("type") == 0 and b.get("lines")]
    if not blocks:
        return []

    def nchars(bs) -> int:
        return sum(len(_line_text(ln)) for b in bs for ln in b.get("lines", []))

    xs0 = min(b["bbox"][0] for b in blocks)
    xs1 = max(b["bbox"][2] for b in blocks)
    text_width = max(xs1 - xs0, 1.0)

    bounds, starts = _detect_columns(blocks, xs0, xs1, text_width)
    edges = [xs0] + bounds + [xs1]
    columns = list(zip(edges, edges[1:]))

    def wide(b) -> bool:
        return (b["bbox"][2] - b["bbox"][0]) > text_width * 0.62

    if len(columns) < 2:
        return sorted(blocks, key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))

    # 每栏都要有实质内容，否则当作误检（表格栅格、缩进列表）
    filled = [c for c in columns if nchars([b for b in blocks
                                            if b["bbox"][0] >= c[0] - 2
                                            and b["bbox"][2] <= c[1] + 2]) >= 120]
    if len(filled) < 2:
        return sorted(blocks, key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))

    def col_of(b) -> int | None:
        """块属于哪一栏。两个条件满足其一，且不得越出本栏：

          ① 左边界贴着该栏起点（正文段、标题都从栏左边起排）；
          ② 宽度接近满栏（justified 正文一定占满，缩进的摘要正文也算）。

        单用 ① 会把缩进 16pt 的摘要正文判成居中行；单用 ② 会让三栏页首那行居中
        的作者信息（恰好落进中间栏的横向区间）被当成正文排到摘要后面。两个一起用
        才两头都不误判：居中短行两条都不满足，自然归入「居中行」。
        """
        x0, x1 = b["bbox"][0], b["bbox"][2]
        for i, (lo, hi) in enumerate(columns):
            if x0 < lo - 3 or x1 > hi + 3:
                continue
            if abs(x0 - starts[i]) <= 12 or (x1 - x0) >= (hi - lo) * 0.7:
                return i
        return None

    spans = sorted([b for b in blocks if wide(b)], key=lambda b: b["bbox"][1])
    span_ids = {id(b) for b in spans}

    def emit(band: list[dict]) -> list[dict]:
        cols: list[list[dict]] = [[] for _ in columns]
        amb: list[dict] = []
        for b in band:
            i = col_of(b)
            (amb if i is None else cols[i]).append(b)
        key = lambda b: (b["bbox"][1], b["bbox"][0])
        for c in cols:
            c.sort(key=key)
        amb.sort(key=key)

        # 首页摘要可能横跨两栏排版。此时作者/Abstract 标题在上，左右栏各有一段
        # 摘要正文，正文区再按栏继续。先识别这组上方的题录块，避免把贴左栏起点
        # 的作者块误当正文而把 Abstract 标题推到整页末尾。
        abstract_head = any(
            canonical_section(_block_text(b)) == "abstract"
            and len(_block_text(b)) <= 24
            for b in band
        )
        front: list[dict] = []
        if abstract_head:
            body_like = []
            for b in band:
                i = col_of(b)
                if i is None:
                    continue
                col_width = columns[i][1] - columns[i][0]
                chars = sum(len(_line_text(ln)) for ln in b.get("lines", []))
                if chars >= 80 and (b["bbox"][2] - b["bbox"][0]) >= col_width * 0.7:
                    body_like.append(b)
            if body_like:
                body_top = min(b["bbox"][1] for b in body_like)
                front = [b for b in band if b["bbox"][1] < body_top - 0.5]
                if front:
                    band = [b for b in band if id(b) not in {id(x) for x in front}]

        if front:
            cols = [[] for _ in columns]
            amb = []
            for b in band:
                i = col_of(b)
                (amb if i is None else cols[i]).append(b)
            for c in cols:
                c.sort(key=key)
            amb.sort(key=key)

            # 有些双栏论文只把 Abstract 放在左栏，右栏顶部其实是 Introduction
            # 的后半段。此时不能把其他栏的顶部块也归入摘要，否则会把正文串进
            # Abstract。只有居中/跨栏的 Abstract 才沿用下面的多栏摘要逻辑。
            abstract_heading = next(
                (b for b in front
                 if canonical_section(_block_text(b)) == "abstract"
                 and len(_block_text(b)) <= 24),
                None,
            )

            def centered_col(b: dict) -> int | None:
                """识别「在某一栏内居中」的短标题，避免把栏内标题当成跨栏标题。"""
                xc = (b["bbox"][0] + b["bbox"][2]) / 2
                for ci, (lo, hi) in enumerate(columns):
                    width = hi - lo
                    if (lo + width * 0.15 <= xc <= hi - width * 0.15
                            and (b["bbox"][2] - b["bbox"][0]) <= width * 0.8):
                        return ci
                return None

            abstract_col = (
                col_of(abstract_heading)
                if abstract_heading is not None and not wide(abstract_heading)
                else None
            )
            if abstract_col is None and abstract_heading is not None:
                abstract_col = centered_col(abstract_heading)

            abstract_blocks: list[dict] = []
            body_cols: list[list[dict]] = []
            for ci, c in enumerate(cols):
                cut = len(c)
                if abstract_col is None or ci == abstract_col:
                    for i, b in enumerate(c):
                        text = _block_text(b)
                        headingish = (
                            canonical_section(text) != "other"
                            or bool(re.match(
                                r"^\d{1,2}(?:\.\d+)*\.?\s+[A-Z\u4e00-\u9fff]",
                                text,
                            ))
                        )
                        if headingish:
                            cut = i
                            break
                else:
                    cut = 0
                abstract_blocks.extend(c[:cut])
                body_cols.append(c[cut:])
            # 摘要顶栏先左后右读完，正文再按整栏继续；这样不会把 Introduction
            # 读到一半后跳回右栏补摘要。居中的短行（页码等）仍放末尾。
            return (sorted(front, key=key) + abstract_blocks
                    + [b for c in body_cols for b in c] + amb)

        # 居中短行若在所有栏内容之上（running header），先出；否则放末尾
        first_y = min([b["bbox"][1] for c in cols for b in c], default=1e9)
        head = [b for b in amb if b["bbox"][1] < first_y]
        tail = [b for b in amb if b["bbox"][1] >= first_y]
        flat = [b for c in cols for b in c]
        return head + flat + tail

    ordered: list[dict] = []
    cursor = -1e9
    for s in spans:
        band = [b for b in blocks
                if id(b) not in span_ids
                and cursor - 1 <= b["bbox"][1] < s["bbox"][1] - 1]
        ordered.extend(emit(band))
        ordered.append(s)
        cursor = s["bbox"][3]
    tail = [b for b in blocks if id(b) not in span_ids and b["bbox"][1] >= cursor - 1]
    ordered.extend(emit(tail))
    return ordered


# ---------------------------------------------------------------- 主解析

def extract_pdf(path: str | Path) -> dict:
    path = Path(path)
    doc = fitz.open(path)
    meta = doc.metadata or {}

    # 1) 收集所有行，带页码与排版属性
    raw_lines: list[dict] = []
    captions: list[dict] = []
    tables: list[dict] = []
    n_images = 0
    page_furniture_removed = 0

    for pno, page in enumerate(doc, start=1):
        n_images += len(page.get_images(full=True))
        for b in order_page_blocks(page):
            for ln in b.get("lines", []):
                t = _clean(_line_text(ln))
                if not t:
                    continue
                if _is_page_furniture(
                        t, ln["bbox"][0], ln["bbox"][1],
                        ln["bbox"][2], ln["bbox"][3],
                        page.rect.width, page.rect.height):
                    page_furniture_removed += 1
                    continue
                raw_lines.append({
                    "text": t,
                    "size": round(_line_size(ln), 1),
                    "bold": round(_line_bold(ln), 2),
                    "page": pno,
                    "x0": round(ln["bbox"][0], 1),
                    "y0": round(ln["bbox"][1], 1),
                    "x1": round(ln["bbox"][2], 1),
                    "y1": round(ln["bbox"][3], 1),
                })

        # 表格（PyMuPDF >= 1.23 才有 find_tables）
        try:
            for tb in page.find_tables().tables:
                data = [[(_clean(c) if c else "") for c in row] for row in tb.extract()]
                cells = sum(len(row) for row in data)
                nonempty = sum(bool(cell.strip()) for row in data for cell in row)
                # 坐标轴框也会被线条识别器当成网格，但几乎没有单元格文本。
                if (data and len(data) > 1
                        and nonempty >= max(4, int(cells * 0.15))):
                    tables.append({
                        "page": pno,
                        "rows": data,
                        "_bbox": tuple(round(v, 1) for v in tb.bbox),
                    })
        except Exception:
            pass

    # 2) 正文基准字号（按字符数加权众数）
    size_weight: dict[float, int] = {}
    for ln in raw_lines:
        size_weight[ln["size"]] = size_weight.get(ln["size"], 0) + len(ln["text"])
    body_size = max(size_weight.items(), key=lambda kv: kv[1])[0] if size_weight else 10.0

    # 2.5) 页眉页脚：在 ≥3 页上重复出现、且很短的同一行。真实论文里是
    #      "Preprint · Under review"、期刊名、页码；不清掉会被当成章节标题。
    per_page: dict[str, set[int]] = {}
    for ln in raw_lines:
        if len(ln["text"]) <= 90:
            per_page.setdefault(ln["text"], set()).add(ln["page"])
    repeat_threshold = max(3, int(doc.page_count * 0.3))
    running = {t for t, pages in per_page.items() if len(pages) >= repeat_threshold}
    if running:
        raw_lines = [ln for ln in raw_lines if ln["text"] not in running]

    # 2.6) 编号独立成行：COLING / ACM 模板把节号排在正文左侧，抽出来是
    #      "2\nExternal Input" 两行。不合并就丢了编号，层级全变 0，
    #      "2.1 Arithmetic..." 和 "2 External..." 也拉平到同一级。
    #      只合并「纯编号行 + 紧邻的短标题行」，普通编号列表动不了。
    NUM_ONLY = re.compile(r"^\d{1,2}(?:\.\d+){0,3}\.?$")
    merged: list[dict] = []
    i = 0
    while i < len(raw_lines):
        ln = raw_lines[i]
        nxt = raw_lines[i + 1] if i + 1 < len(raw_lines) else None
        if (nxt is not None and NUM_ONLY.match(ln["text"])
                and ln["size"] >= body_size * 0.95
                and nxt["page"] == ln["page"]
                and -body_size * 3 <= (nxt["y0"] - ln["y0"]) <= body_size * 3
                and len(nxt["text"].split()) <= 6
                and not nxt["text"][:1].islower()
                and (
                    looks_like_heading(
                        nxt["text"], nxt["size"], body_size, nxt["bold"])
                    or (
                        "." in ln["text"]
                        and nxt["bold"] >= 0.5
                        and nxt["size"] >= body_size * 0.9
                    )
                )):
            title_parts = [nxt["text"]]
            j = i + 2
            prev = nxt
            while j < len(raw_lines):
                cont = raw_lines[j]
                gap = cont["y0"] - prev["y0"]
                if (cont["page"] != nxt["page"]
                        or abs(cont["x0"] - nxt["x0"]) > 1.5
                        or abs(cont["size"] - nxt["size"]) > 0.2
                        or cont["bold"] < 0.5
                        or not 0 < gap <= body_size * 3
                        or cont["text"].endswith((".", "。", ";", "；", ",", "，", ":", "："))
                        or len(" ".join(title_parts + [cont["text"]]).split()) > 8):
                    break
                title_parts.append(cont["text"])
                prev = cont
                j += 1
            merged.append({**nxt,
                           "text": f"{ln['text'].rstrip('.')} {' '.join(title_parts)}",
                           "x0": min(ln["x0"], nxt["x0"])})
            i = j
            continue
        merged.append(ln)
        i += 1
    raw_lines = merged

    # 3) 标题：PDF 元数据里的标题经常是垃圾（"2026 版"、"Microsoft Word - ..."），
    #    太短或没有实字时，退到首页最大字号行，再退到文件名。
    def _weak(t: str) -> bool:
        return len(t.strip()) < 6 or not re.search(r"[A-Za-z\u4e00-\u9fff]{3}", t)

    page1 = [ln for ln in raw_lines if ln["page"] == 1]
    top_line = max(page1[:14], key=lambda ln: ln["size"])["text"] if page1 else ""
    title = _clean(meta.get("title") or "")
    if _weak(title):
        title = top_line if not _weak(top_line) else path.stem
    authors = _clean(meta.get("author") or "")

    # 4) 切章节
    # 首页摘要之前是题录区（标题、作者、单位、脚注），那里的粗体大字
    # 经常被误判成章节，所以先找到摘要标题的位置，之前的一律归入 front。
    abstract_pos = None
    for i, ln in enumerate(raw_lines[:60]):
        if canonical_section(ln["text"]) == "abstract" and looks_like_heading(
                ln["text"], ln["size"], body_size, ln["bold"]):
            abstract_pos = i
            break

    sections: list[dict] = []
    cur = {"heading": "_front", "canonical": "front", "level": 0, "page_start": 1, "lines": []}
    for idx, ln in enumerate(raw_lines):
        t = ln["text"]
        if abstract_pos is not None and idx < abstract_pos:
            cur["lines"].append(ln)          # 题录区：不做标题判定
            continue
        is_head = looks_like_heading(t, ln["size"], body_size, ln["bold"]) and t != title
        if is_head:
            if cur["lines"]:
                sections.append(cur)
            lvl = 0
            m = re.match(r"^(\d+(?:\.\d+)*)", t)
            if m:
                lvl = m.group(1).count(".") + 1
            cur = {
                "heading": t,
                "canonical": canonical_section(t),
                "level": lvl,
                "page_start": ln["page"],
                "lines": [],
            }
        else:
            cur["lines"].append(ln)
    if cur["lines"]:
        sections.append(cur)

    # 5) 回填页码区间 + 文本
    for i, s in enumerate(sections):
        pages = [ln["page"] for ln in s["lines"]] or [s["page_start"]]
        s["page_start"] = min(pages + [s["page_start"]])
        s["page_end"] = max(pages)
        s["text"] = dehyphenate("\n".join(ln["text"] for ln in s["lines"])).strip()
        s["_page_texts"] = [
            {
                "page": page,
                "text": dehyphenate("\n".join(
                    ln["text"] for ln in s["lines"] if ln["page"] == page
                )).strip(),
            }
            for page in sorted(set(pages))
        ]
        s["n_words"] = len(s["text"].split())
        del s["lines"]

    # 5.5) 正文区里没归类的小节（综述的分类体系、非标准命名的评测节）。
    #      只报告线索，不猜 canonical —— 见 describe_unlabeled_body 注释。
    unlabeled_body = describe_unlabeled_body(sections)

    # 6) 图表标题（从全文行里捞，避免依赖分节）
    #    两个坑：同一图注会在多页重复出现；正文里 "Table 1 shows…" 也会命中前缀。
    seen_caps: dict[tuple, dict] = {}
    for ln in raw_lines:
        m = CAPTION_RE.match(ln["text"])
        if not m or len(ln["text"]) > 300:
            continue
        kind = "table" if re.match(r"^\s*(表|table)", ln["text"], re.I) else "figure"
        after = ln["text"][m.end():].strip()
        if re.match(r"(shows?|lists?|reports?|presents?|summari[sz]es?|illustrates?|compares?|depicts?|gives?)",
                    after[:14], re.I):
            continue                      # 正文引用句，不是图注
        key = (kind, f"{m.group(1).strip()}{m.group(2)}")
        cand = {
            "kind": kind,
            "label": key[1],
            "text": _clean(ln["text"]),
            "page": ln["page"],
            "_bbox": (ln["x0"], ln["y0"], ln["x1"], ln["y1"]),
        }
        if key not in seen_caps or len(cand["text"]) > len(seen_caps[key]["text"]):
            seen_caps[key] = cand
    captions = sorted(seen_caps.values(), key=lambda c: (c["page"], c["label"]))

    # 无框线表格常被默认的 lines 策略漏掉。以表题注为锚，在相邻文本块上改用
    # text 策略重抽，既保留表格行列，也避免把附近图表的坐标轴误当表格。
    pages = {i: page for i, page in enumerate(doc, start=1)}
    for cap in (c for c in captions if c["kind"] == "table"):
        page = pages[cap["page"]]
        cx0, cy0, cx1, cy1 = cap["_bbox"]
        candidates: list[tuple[float, tuple[float, float, float, float]]] = []
        for block in page.get_text("dict").get("blocks", []):
            if block.get("type") != 0 or len(block.get("lines", [])) < 2:
                continue
            block_text = _block_text(block)
            if re.match(r"^\s*(表|table)\s*(?:\d+|[IVX]+)\s*[.:：、]?",
                        block_text, re.I):
                continue
            bx0, by0, bx1, by1 = block["bbox"]
            overlap = max(0.0, min(cx1, bx1) - max(cx0, bx0))
            if overlap < (cx1 - cx0) * 0.5:
                continue
            gap = max(by0 - cy1, cy0 - by1, 0.0)
            if gap <= 36:
                score = gap - len(block.get("lines", [])) * 0.1
                candidates.append((
                    score,
                    (round(bx0, 1), round(by0, 1), round(bx1, 1), round(by1, 1)),
                ))
        if not candidates:
            continue
        _, (bx0, by0, bx1, by1) = min(candidates, key=lambda item: item[0])
        body_block = next(
            (block for block in page.get_text("dict").get("blocks", [])
             if block.get("type") == 0
             and tuple(round(v, 1) for v in block["bbox"]) == (bx0, by0, bx1, by1)),
            None,
        )
        aligned = _aligned_table_rows(body_block) if body_block else []
        if aligned:
            bbox = (round(bx0, 1), round(by0, 1), round(bx1, 1), round(by1, 1))
            overlap_existing = any(
                t["page"] == cap["page"]
                and fitz.Rect(t["_bbox"]).intersects(fitz.Rect(bbox))
                for t in tables
            )
            if not overlap_existing:
                tables.append({"page": cap["page"], "rows": aligned, "_bbox": bbox})
                continue
        clip = fitz.Rect(bx0 - 3, by0 - 3, bx1 + 3, by1 + 3)
        try:
            found = page.find_tables(
                strategy="text", clip=clip, use_layout=False
            ).tables
        except Exception:
            continue
        for tb in found:
            data = [[(_clean(c) if c else "") for c in row] for row in tb.extract()]
            cells = sum(len(row) for row in data)
            nonempty = sum(bool(cell.strip()) for row in data for cell in row)
            if not data or len(data) < 2 or nonempty < max(8, int(cells * 0.25)):
                continue
            bbox = tuple(round(v, 1) for v in tb.bbox)
            overlap_existing = any(
                t["page"] == cap["page"]
                and fitz.Rect(t["_bbox"]).intersects(fitz.Rect(bbox))
                for t in tables
            )
            if not overlap_existing:
                tables.append({"page": cap["page"], "rows": data, "_bbox": bbox})

    tables.sort(key=lambda t: (t["page"], t["_bbox"][1], t["_bbox"][0]))
    for table in tables:
        table.pop("_bbox", None)
    for caption in captions:
        caption.pop("_bbox", None)

    # 7) 参考文献条目
    # 两种主流格式：编号制 [12] / 1.  ，以及作者-年份制（ACL、EMNLP、Springer 常用）
    def join_lines(buf: list[str]) -> str:
        """合并折行，处理连字符断词：Quantify- / ing → Quantifying。"""
        out = ""
        for line in buf:
            if not out:
                out = line
            elif out.endswith("-") and line[:1].islower():
                out = out[:-1] + line
            else:
                out = out + " " + line
        return _clean(out)

    def looks_like_ref_start(lines: list[str], i: int) -> bool:
        ln = lines[i]
        if not re.match(r"^[A-Z][\w'’\-]+", ln):
            return False
        # 开头是「姓, 名」或「名 姓 姓」并在一两行内出现 . 20xx.
        window = " ".join(lines[i:i + 3])[:220]
        return bool(re.search(r"\.\s*(?:19|20)\d{2}[a-z]?\.", window))

    references: list[str] = []
    ref_start = None
    for i, ln in enumerate(raw_lines):
        if canonical_section(ln["text"]) == "references" and looks_like_heading(
                ln["text"], ln["size"], body_size, ln["bold"]):
            ref_start = i
            break
    if ref_start is not None:
        # 参考文献跨页后常被后续"假标题"截断，所以从标题一直取到文末，
        # 再用「含年份」这条硬条件把非条目残片滤掉。
        tail = [x["text"] for x in raw_lines[ref_start + 1:] if x["text"].strip()]
        # 附录/清单之前收尾，否则附录条目会并进最后一条参考
        cut = len(tail)
        for i, x in enumerate(tail):
            if x.startswith("□") or re.match(r"^(?:Appendix|Appendices|附录|补充材料)", x):
                cut = i
                break
        lines = tail[:cut]
        # 编号制只看 [12] 或 1. / 12. ；"2002." 这种年份行绝不能当编号标志
        numbered_fmt = any(re.match(r"^(?:\[\d+\]|\d{1,2}\.\s)", x) for x in lines[:40])
        buf: list[str] = []
        for i, line in enumerate(lines):
            is_new = (re.match(r"^(?:\[\d+\]|\d{1,2}\.\s)", line) is not None) \
                if numbered_fmt else looks_like_ref_start(lines, i)
            # 上一条还没收尾 → 当前行是它的续行（多作者被折行的常见情况）。
            # 注意：不少条目以 DOI/URL 结尾，没有句号，所以数字、斜杠、右括号
            # 也算收尾，否则整段会被并成一条。
            if is_new and buf and not re.search(r"[.?!。：”’\)]|\d|/$", buf[-1].strip()):
                is_new = False
            if buf and is_new:
                references.append(join_lines(buf))
                buf = [line]
            elif buf:
                buf.append(line)
            else:
                buf = [line]
        if buf:
            references.append(join_lines(buf))
    # 去掉明显不是条目的残片（太短、没年份）
    references = [r for r in references
                  if len(r) >= 30 and re.search(r"(?:19|20)\d{2}", r)]

    # 8) 公式块（行内数学符号密度高 / 以 = 为中心的行）
    formulas = []
    for s in sections:
        for line in s["text"].split("\n"):
            if len(line) < 200 and (
                line.count("=") == 1 and re.search(r"[∑∫∏√±≤≥≈∈∂∇α-ωΑ-Ω]", line)
                or line.count("$") >= 2
                or (len(line.split()) <= 12 and line.count("=") >= 1 and
                    sum(c.isalpha() for c in line) < len(line) * 0.55)
            ):
                label = None
                m_label = re.search(r"(?:\(|\[)(\d+[a-z]?)(?:\)|\])\s*$", line)
                if m_label:
                    label = f"Eq.{m_label.group(1)}"
                formulas.append({"label": label, "page": s["page_start"], "text": line})

    # 9) 文档类型守卫：不是每份 PDF 都是论文。试卷、讲义、说明书的"编号行"
    #    会被误当章节，所以这里给出显式判断，下游据此决定是否按笔记流程走。
    found = {s["canonical"] for s in sections}
    core_hits = [k for k in CORE_SECTIONS if k in found]
    doc_type = "paper" if (len(core_hits) >= 3 and len(references) >= 3) else "other"
    warnings: list[str] = []
    removed_furniture = len(running) + page_furniture_removed
    if doc_type != "paper":
        warnings.append(
            f"未识别到论文型章节结构（核心节命中 {len(core_hits)}/{len(CORE_SECTIONS)}，"
            f"参考文献 {len(references)} 条）：按通用长文档处理，笔记的"
            "「方法/实验/结论」小节可能不适用")
    if removed_furniture:
        warnings.append(f"已剔除 {removed_furniture} 条页眉/页脚")
    if doc.page_count > 1 and not captions and n_images:
        warnings.append(f"检出 {n_images} 张图片但无图注，图表清单可能为空")
    if body_size < 8:
        warnings.append(f"正文基准字号仅 {body_size}pt，字号启发式可能不稳")

    out = {
        "source": {"file": path.name, "path": str(path.resolve()), "pages": doc.page_count},
        "meta": {
            "title": title,
            "authors": authors,
            "year": (meta.get("creationDate") or "")[:10] or "",
            "publisher": _clean(meta.get("producer") or ""),
            "body_font_size": body_size,
        },
        "diagnostics": {
            "doc_type": doc_type,
            "core_sections_found": core_hits,
            "unlabeled_body": unlabeled_body,
            "running_headers_removed": removed_furniture,
            "warnings": warnings,
        },
        "stats": {
            "n_lines": len(raw_lines),
            "n_sections": len(sections),
            "n_figures": sum(1 for c in captions if c["kind"] == "figure"),
            "n_tables": max(len(tables), sum(1 for c in captions if c["kind"] == "table")),
            "n_images": n_images,
            "n_references": len(references),
            "n_formulas": len(formulas),
        },
        "sections": sections,
        "captions": captions,
        "tables": tables,
        "references": references,
        "formulas": formulas[:40],
    }
    doc.close()
    return out


# ---------------------------------------------------------------- 渲染

def render_markdown(ex: dict) -> str:
    m, s = ex["meta"], ex["stats"]
    out = [
        f"# {m['title'] or '(untitled)'}",
        "",
        f"- 作者：{m['authors'] or '—'}",
        f"- 页数：{ex['source']['pages']}　分节：{s['n_sections']}　图：{s['n_figures']}　表：{s['n_tables']}　参考文献：{s['n_references']}",
        f"- 类型判定：{ex.get('diagnostics', {}).get('doc_type', '—')}",
    ]
    for w in ex.get("diagnostics", {}).get("warnings", []):
        out.append(f"- ⚠ {w}")
    out.append("")
    for sec in ex["sections"]:
        if not sec.get("text"):
            continue
        out.append(f"## {sec['heading']}  [p.{sec['page_start']}–{sec['page_end']}]")
        out.append("")
        out.append(sec["text"])
        out.append("")
    if ex["captions"]:
        out.append("## 图表标题清单")
        out.append("")
        for c in ex["captions"]:
            out.append(f"- `{c['label']}` ({c['kind']}, p.{c['page']}) {c['text']}")
        out.append("")
    return "\n".join(out)


def render_digest(ex: dict, max_chars: int = 6000) -> str:
    """给 LLM 的分节投喂包：每节带上限长度，标注页码，避免超长丢中段。"""
    out = [
        "<!-- 由 extract.py 生成；每节均已标注页码，引用时请沿用该页码 -->",
        f"# 论文：《{ex['meta']['title']}》",
    ]
    for w in ex.get("diagnostics", {}).get("warnings", []):
        out.append(f"<!-- ⚠ {w} -->")
    out.append("")
    for sec in ex["sections"]:
        t = sec.get("text") or ""
        if not t:
            continue
        head = f"## {sec['heading']}（canonical={sec['canonical']}, p.{sec['page_start']}–{sec['page_end']}）"
        if len(t) > max_chars:
            half = max_chars // 2
            t = t[:half] + f"\n…[中略 {len(t) - max_chars} 字]…\n" + t[-half:]
        out.append(head)
        out.append(t)
        out.append("")
    return "\n".join(out)


def process_one(pdf: str | Path, outdir: str | Path) -> dict:
    pdf = Path(pdf)
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    ex = extract_pdf(pdf)
    stem = pdf.stem
    (outdir / f"{stem}.extract.json").write_text(
        json.dumps(ex, ensure_ascii=False, indent=2), encoding="utf-8")
    (outdir / f"{stem}.extract.md").write_text(render_markdown(ex), encoding="utf-8")
    (outdir / f"{stem}.digest.md").write_text(render_digest(ex), encoding="utf-8")
    return ex


def collect_inputs(targets: list[str], recursive: bool) -> list[Path]:
    files: list[Path] = []
    for t in targets:
        p = Path(t)
        if p.is_dir():
            it = p.rglob("*.pdf") if recursive else p.glob("*.pdf")
            files.extend(sorted(it))
        elif p.suffix.lower() == ".pdf":
            files.append(p)
    return files


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="PDF 论文 → 结构化中间件")
    ap.add_argument("inputs", nargs="+", help="PDF 文件或目录")
    ap.add_argument("-o", "--outdir", default="extract_out")
    ap.add_argument("--recursive", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)

    files = collect_inputs(a.inputs, a.recursive)
    if not files:
        print("✗ 没找到 PDF", file=sys.stderr)
        return 2
    for f in files:
        ex = process_one(f, a.outdir)
        if not a.quiet:
            s = ex["stats"]
            print(f"✓ {f.name}: {ex['source']['pages']}p / "
                  f"{s['n_sections']}节 / 图{s['n_figures']} 表{s['n_tables']} "
                  f"式{s['n_formulas']} 参考{s['n_references']} → {a.outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
