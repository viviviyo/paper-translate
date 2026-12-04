#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
verify.py — 润色保真校验：改语言可以，改事实不行。

润色最大的风险不是改得不好看，而是**悄悄改掉了数字、引用或术语**，而作者没发现。
本脚本只做机器能确定判断的事，不做"语义等价"的过度承诺：

  F1 数值   数字、百分比、小数、单位（含千分位归一化）必须完全一致
  F2 引用   [12]、(Smith et al., 2020) 等引用标记必须一一对应
  F3 术语   缩写与首字母大写专名（SNAP、LaTeX、Transformer）不得消失或新增
  F4 否定   否定词（not / no / never / 无 / 未 / 不）数量不得无故减少（否定被抹掉是致命的）
  F5 长度   润色稿长度应在原文 0.6–1.15 倍之间（中文稿放宽到 0.5，套话密度更高）；
            暴涨=加了原文没有的内容，暴跌=删掉了限定条件

度量单位：英文按词、中文按字。中文若只按英文词数统计会恒为 0，F5 会永远误报。

退出码 0 = 可提交；1 = 存在 F 级差异。

用法：
  python verify.py draft.md polished.md
  python verify.py draft.md polished.md --json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

#: 数值 + 可选单位。「percentage points / 个百分点」必须单独识别：
#: 它们是百分点，不是百分比，统一归成 % 会把「12.6 个百分点」判成 12.6%，
#: 于是忠实保留了原文的译文反而被报成「数值丢失」。
NUM = re.compile(r"\d+(?:[.,]\d+)*(?:\s*(?:percentage\s+points?|个百分点|pp|%|％|percent))?",
                 re.I)
CITE = re.compile(r"\[\d+(?:\s*[,\-–]\s*\d+)*\]|\([A-Z][A-Za-z\-]+(?:\s+et\s+al\.?)?,\s*\d{4}\)")
ACRONYM = re.compile(r"\b[A-Z][A-Z0-9]{2,}s?\b")   # 允许复数：PDF / PDFs
CAMEL = re.compile(r"\b(?:[A-Z][a-z]+[A-Z][A-Za-z]*|LaTeX|Transformer|BERT|ResNet)\b")
NEG = re.compile(r"\b(?:not|no|never|none|neither|nor|cannot|can't|doesn't|isn't|aren't|without)\b|不|未|无|没", re.I)
WORD = re.compile(r"[A-Za-z][A-Za-z'\-]*|\d")
CJK = re.compile(r"[\u4e00-\u9fff]")


def n_units(text: str) -> int:
    """长度单位：汉字按字、英文按词。中文若只按词数统计会恒为 0，
    F5「长度比」就会算成 0%，对中文稿永远是假告警。"""
    return len(CJK.findall(text)) + len(WORD.findall(text))



def norm_num(tok: str) -> str:
    t = re.sub(r"[,\s]", "", tok or "").lower().replace("％", "%")
    if re.search(r"(?:percentage\s*points?|个百分点|pp)$", t):
        return re.sub(r"(?:percentage\s*points?|个百分点|pp)$", "", t) + "pp"
    if t.endswith("percent"):
        return t[:-len("percent")] + "%"
    return t


def nums(text: str) -> Counter:
    return Counter(norm_num(m.group(0)) for m in NUM.finditer(text))


def cites(text: str) -> Counter:
    return Counter(re.sub(r"\s+", "", m.group(0)) for m in CITE.finditer(text))


def terms(text: str) -> set[str]:
    """术语用集合比较：同一术语多提一次不算问题，消失才算。"""
    toks: set[str] = set()
    for m in ACRONYM.finditer(text):
        t = m.group(0)
        if t.endswith("s") and t[:-1].isupper():
            t = t[:-1]          # PDFs → PDF
        if t.isupper():
            toks.add(t)
    toks |= {m.group(0) for m in CAMEL.finditer(text)}
    return toks


def verify(src: str, dst: str) -> dict:
    issues = []
    ns, nd = nums(src), nums(dst)
    for tok, c in (ns - nd).items():
        issues.append({"code": "F1", "level": "F", "msg": f"数值 `{tok}` 消失（原 {c} 次）"})
    for tok, c in (nd - ns).items():
        issues.append({"code": "F1", "level": "F", "msg": f"数值 `{tok}` 是新增的（润色稿 {c} 次，原文 0 次）"})

    cs, cd = cites(src), cites(dst)
    for tok in cs - cd:
        issues.append({"code": "F2", "level": "F", "msg": f"引用 `{tok}` 丢失"})
    for tok in cd - cs:
        issues.append({"code": "F2", "level": "F", "msg": f"引用 `{tok}` 是新增的"})

    ts, td = terms(src), terms(dst)
    for tok in sorted(ts - td):
        issues.append({"code": "F3", "level": "F", "msg": f"术语/缩写 `{tok}` 在润色稿中消失"})
    for tok in sorted(td - ts):
        issues.append({"code": "F3", "level": "W", "msg": f"术语/缩写 `{tok}` 是新增的"})

    neg_s, neg_d = len(NEG.findall(src)), len(NEG.findall(dst))
    if neg_d < neg_s:
        issues.append({"code": "F4", "level": "F",
                       "msg": f"否定词由 {neg_s} 个减到 {neg_d} 个，可能改变了论断强度"})

    ws, wd = n_units(src), n_units(dst)
    ratio = wd / max(ws, 1)
    # 中文稿的套话/冗余密度普遍高于英文，正常润色压缩 40% 不算删内容；
    # 英文压到 60% 以下才可疑。
    zh_share = len(CJK.findall(src)) / max(ws, 1)
    lo = 0.5 if zh_share > 0.3 else 0.6
    if ratio > 1.15:
        issues.append({"code": "F5", "level": "W", "msg": f"长度增加 {ratio:.0%}，可能引入了原文没有的内容"})
    elif ratio < lo:
        issues.append({"code": "F5", "level": "W", "msg": f"长度压缩到 {ratio:.0%}，可能删掉了限定条件"})

    fatal = [i for i in issues if i["level"] == "F"]
    return {
        "passed": not fatal,
        "n_fatal": len(fatal),
        "n_warn": len(issues) - len(fatal),
        "words": {"src": ws, "dst": wd, "ratio": round(ratio, 3)},
        "numbers": {"src": sum(ns.values()), "dst": sum(nd.values())},
        "citations": {"src": sum(cs.values()), "dst": sum(cd.values())},
        "terms_lost": sorted({i["msg"].split("`")[1] for i in fatal if i["code"] == "F3"}),
        "terms_added": sorted({i["msg"].split("`")[1] for i in issues if i["code"] == "F3" and i["level"] == "W"}),
        "issues": issues,
    }


def render(rep: dict) -> str:
    icon = "✓" if rep["passed"] else "✗"
    lines = [
        f"{icon} 保真校验：F 级 {rep['n_fatal']} 项，W 级 {rep['n_warn']} 项",
        f"  词数 {rep['words']['src']} → {rep['words']['dst']}（{rep['words']['ratio']:.0%}）｜"
        f" 数值 {rep['numbers']['src']} → {rep['numbers']['dst']} ｜"
        f" 引用 {rep['citations']['src']} → {rep['citations']['dst']}",
    ]
    for i in rep["issues"]:
        lines.append(f"  [{i['level']}] {i['code']} {i['msg']}")
    lines.append("  → 可以提交" if rep["passed"] else "  → 数值/引用/术语有漂移，必须回改")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="润色保真校验")
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rep = verify(Path(a.src).read_text(encoding="utf-8"),
                 Path(a.dst).read_text(encoding="utf-8"))
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(render(rep))
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
