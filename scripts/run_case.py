#!/usr/bin/env python3
"""run_case.py — 文献翻译的评测入口：/input → /app/output/result.json

两段式设计（这是本 Skill 的立场）：
  脚本负责「切段 + 术语锁定 + 译文核验」这些确定性工作，
  模型负责「翻译」这件它擅长的事。不让模型既当运动员又当裁判。

第一次运行：切段，产出 `worksheet.md`（待译清单）和 `segments.json`。
把译文写进 `/app/output/translations.json`（格式 {"S01-P01": "译文…"}）后再跑一次，
就会产出带逐段核验的 `result.json`。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import extract  # noqa: E402
import verify  # noqa: E402

INPUT_ROOTS = ("/input", "/app/input", "/app/work", "/app/data", "/workspace/input", "/workspace")
OUTPUT_ROOTS = ("/app/output", "/app/outputs", "/workspace/outputs")

NEG_EN = re.compile(r"\b(not|no|never|without|cannot|can't|nor|neither|fail(?:ed|s)? to)\b", re.I)
NEG_ZH = re.compile(r"(不|未|无|非|没有|无法|未能|缺乏|排除)")
HEDGE_EN = re.compile(r"\b(?:may|might)\b|\bat\s+least\b")
HEDGE_ZH = re.compile(r"(可能|也许|或许|未必|至少)")


def _writable(p: Path) -> bool:
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".w"
        probe.write_text("1", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _pick(preferred: Path, roots: tuple[str, ...], want_json: bool = False) -> Path:
    if preferred.is_dir():
        return preferred
    for cand in roots:
        d = Path(cand)
        if d.is_dir() and (any(d.glob("*.json")) or any(d.glob("*.pdf"))):
            return d
    return preferred


def _load_glossary(indir: Path) -> dict[str, list[str]]:
    """术语表：标准译名,变体1,变体2（首列是「该用的那个」）。"""
    table: dict[str, list[str]] = {}
    for p in list(indir.glob("*glossary*.csv")) + list(indir.glob("*term*.csv")):
        try:
            for i, line in enumerate(p.read_text(encoding="utf-8-sig").splitlines()):
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                cells = [c.strip() for c in line.split(",") if c.strip()]
                if len(cells) >= 2:
                    table[cells[0]] = cells[1:]
        except OSError:
            continue
    return table


SENT_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\[])")


def _section_text_by_page(sec: dict) -> tuple[str, list[tuple[int, int, int]]]:
    """拼接章节文本，并记录每个字符区间来自哪一页。"""
    chunks = sec.get("_page_texts") or [
        {"page": sec.get("page_start"), "text": sec.get("text") or ""}
    ]
    parts: list[str] = []
    ranges: list[tuple[int, int, int]] = []
    pos = 0
    for chunk in chunks:
        text = re.sub(r"\s*\n\s*", " ", chunk.get("text") or "").strip()
        text = extract.dehyphenate(text)
        if not text:
            continue
        if parts:
            parts.append(" ")
            pos += 1
        start = pos
        parts.append(text)
        pos += len(text)
        ranges.append((start, pos, int(chunk.get("page") or sec.get("page_start") or 1)))
    return "".join(parts), ranges


def _page_at(offset: int, ranges: list[tuple[int, int, int]], fallback: int) -> int:
    for start, end, page in ranges:
        if start <= offset < end:
            return page
    return ranges[-1][2] if ranges else fallback


def _segments(raw: dict) -> list[dict]:
    """切段：先按章，再按句边界合并成 ~180 字以上的语义段，段号与原文页码一一对应。

    页眉页脚与版式换行已在 extract 阶段处理，这里只需要还原句子边界，
    不要按行切——按行切出来的"段"没有语义完整性，翻译质量会崩。
    """
    segs: list[dict] = []
    for si, sec in enumerate(raw.get("sections") or [], start=1):
        heading = sec.get("heading") or ""
        if heading.strip().lower() in ("_front", "front matter"):
            continue  # 标题/作者属于元数据，不是待译正文
        text = (sec.get("text") or "").strip()
        if not text:
            continue
        flat, page_ranges = _section_text_by_page(sec)
        sentences: list[dict] = []
        cursor = 0
        for match in SENT_END.finditer(flat):
            source = flat[cursor:match.start()].strip()
            if source:
                start = flat.find(source, cursor)
                end = start + len(source)
                sentences.append({
                    "source": source,
                    "page_start": _page_at(start, page_ranges, sec.get("page_start")),
                    "page_end": _page_at(max(start, end - 1), page_ranges, sec.get("page_start")),
                })
            cursor = match.end()
        source = flat[cursor:].strip()
        if source:
            start = flat.find(source, cursor)
            end = start + len(source)
            sentences.append({
                "source": source,
                "page_start": _page_at(start, page_ranges, sec.get("page_start")),
                "page_end": _page_at(max(start, end - 1), page_ranges, sec.get("page_start")),
            })

        buf: list[dict] = []
        size = 0
        pi = 0
        for sent in sentences:
            buf.append(sent)
            size += len(sent["source"])
            if size >= 180:
                pi += 1
                segs.append({
                    "seg_id": f"S{si:02d}-P{pi:02d}",
                    "section": heading,
                    "page": buf[0]["page_start"],
                    "page_end": buf[-1]["page_end"],
                    "source": " ".join(x["source"] for x in buf),
                })
                buf, size = [], 0
        if buf:
            pi += 1
            segs.append({
                "seg_id": f"S{si:02d}-P{pi:02d}",
                "section": heading,
                "page": buf[0]["page_start"],
                "page_end": buf[-1]["page_end"],
                "source": " ".join(x["source"] for x in buf),
            })
    return segs


def _check_segment(src: str, dst: str, glossary: dict[str, list[str]]) -> list[str]:
    """逐段核验：只报「译文把原文的事实改掉了」这一类问题。"""
    issues: list[str] = []
    s_nums, d_nums = verify.nums(src), verify.nums(dst)
    missing = s_nums - d_nums
    if missing:
        issues.append("数值丢失：" + "、".join(sorted(missing)))
    extra = d_nums - s_nums
    if extra:
        issues.append("译文多出原文没有的数值：" + "、".join(sorted(extra)))

    s_cite, d_cite = verify.cites(src), verify.cites(dst)
    if s_cite - d_cite:
        issues.append("引用标记丢失：" + "、".join(sorted(s_cite - d_cite)))

    s_neg = len(NEG_EN.findall(src))
    d_neg = len(NEG_ZH.findall(dst))
    if s_neg and not d_neg:
        issues.append(f"否定语气消失：原文 {s_neg} 处否定，译文未检出")
    elif s_neg and d_neg < s_neg:
        issues.append(f"否定次数减少：原文 {s_neg} 处，译文 {d_neg} 处")

    s_hedge = len(HEDGE_EN.findall(src))
    d_hedge = len(HEDGE_ZH.findall(dst))
    if s_hedge and d_hedge < s_hedge:
        issues.append(f"可能性/限定语气减弱：原文 {s_hedge} 处，译文 {d_hedge} 处")

    for canonical, variants in glossary.items():
        for v in variants:
            if v in dst:
                issues.append(f"术语用了变体「{v}」，应统一为「{canonical}」")
    return issues


def run(indir: Path, outdir: Path, case_id_in: str = "") -> dict:
    case: dict = {}
    for name in ("case.json", "input.json", "task.json"):
        p = indir / name
        if p.is_file():
            try:
                case = json.loads(p.read_text(encoding="utf-8"))
                break
            except (json.JSONDecodeError, OSError):
                case = {}
    case_id = str(case.get("case_id") or case_id_in or "unknown")
    contract = case.get("output_contract") or {}
    if isinstance(contract, list):
        contract = {k: None for k in contract}

    pdfs = sorted(p for p in indir.rglob("*") if p.suffix.lower() == ".pdf")
    if not pdfs:
        res = {
            "case_id": case_id,
            "status": "failed",
            "error": "输入目录下没有 PDF，无法切段翻译。",
            "uncertainty": ["未找到 .pdf 文件；未做任何猜测性输出。"],
        }
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "result.json").write_text(
            json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        return res

    raw = extract.extract_pdf(pdfs[0])
    segs = _segments(raw)
    glossary = _load_glossary(indir)

    # 译文来源：优先输入目录，其次输出目录（模型写回同一位置也能被读到）
    translations: dict[str, str] = {}
    for cand in (indir / "translations.json", outdir / "translations.json"):
        if cand.is_file():
            try:
                translations = json.loads(cand.read_text(encoding="utf-8"))
                break
            except (json.JSONDecodeError, OSError):
                continue

    outdir.mkdir(parents=True, exist_ok=True)
    for s in segs:
        s["translation"] = translations.get(s["seg_id"]) or ""
        s["checks"] = []

    translated = [s for s in segs if s["translation"]]
    missing = [s["seg_id"] for s in segs if not s["translation"]]

    issues_total: list[dict] = []
    for s in translated:
        problems = _check_segment(s["source"], s["translation"], glossary)
        s["checks"] = problems
        if problems:
            issues_total.append({"seg_id": s["seg_id"], "page": s["page"], "issues": problems})
        else:
            s["checks"] = []

    if translated and not missing:
        status = "ok"
    elif translated:
        status = "partial"
    else:
        status = "partial"   # 只切了段还没译：如实报 partial，不冒充完成

    uncertainty: list[str] = []
    if not translated:
        uncertainty.append(
            "尚未收到任何译文：本次只产出待译清单（worksheet.md / segments.json）。"
            "请把译文写入 translations.json 后重跑，才能得到核验结果。")
    if missing and translated:
        uncertainty.append(f"有 {len(missing)} 段未译：{', '.join(missing[:10])}")
    if not glossary:
        uncertainty.append("输入未提供术语表，术语一致性未做强制校验。")

    res = {
        "case_id": case_id,
        "status": status,
        "document": {
            "file": (raw.get("source") or {}).get("file"),
            "pages": (raw.get("source") or {}).get("pages"),
            "title": (raw.get("meta") or {}).get("title"),
        },
        "segments": [
            {
                "seg_id": s["seg_id"],
                "section": s["section"],
                "page": s["page"],
                "page_end": s.get("page_end", s["page"]),
                "source": s["source"],
                "translation": s["translation"],
                "issues": s["checks"],
            }
            for s in segs
        ],
        "glossary": glossary,
        "fidelity_issues": issues_total,
        "sources": [
            {
                "kind": "segment",
                "page": s["page"],
                "page_end": s.get("page_end", s["page"]),
                "seg_id": s["seg_id"],
            }
            for s in segs
        ],
        "stats": {
            "segments": len(segs),
            "translated": len(translated),
            "issues": len(issues_total),
        },
        "uncertainty": uncertainty,
    }
    for key in contract:
        res.setdefault(key, None)
    if contract:
        res["output_contract_echo"] = list(contract.keys())

    (outdir / "result.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    (outdir / "segments.json").write_text(
        json.dumps(res["segments"], ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# 待译清单（段号与原文页码一一对应）", ""]
    for s in segs:
        page_label = (
            f"p.{s['page']}"
            if s.get("page_end", s["page"]) == s["page"]
            else f"p.{s['page']}–{s['page_end']}"
        )
        lines.append(f"## {s['seg_id']}  ·  {s['section']}  ·  {page_label}")
        lines.append("")
        lines.append(s["source"])
        lines.append("")
        if s["translation"]:
            lines.append(f"**译文**：{s['translation']}")
            lines.append("")
    (outdir / "worksheet.md").write_text("\n".join(lines), encoding="utf-8")
    return res


def _pick_output(preferred: Path) -> Path:
    if _writable(preferred):
        return preferred
    for cand in OUTPUT_ROOTS:
        d = Path(cand)
        if _writable(d):
            return d
    return preferred


def _mirror(outdir: Path, names: tuple[str, ...], roots: tuple[str, ...] | None = None) -> list[str]:
    """把交付物镜像到其余候选输出根。

    平台验收侧实际扫的根是 /app/outputs 与 /workspace/outputs，不是 /app/output。
    只在父目录已存在时启用，避免 Windows 把 /app 解析成 C:/app 到处乱建目录。
    返回实际写入的目录列表（便于测试与日志）。
    """
    done: list[str] = []
    for cand in (roots if roots is not None else OUTPUT_ROOTS):
        d = Path(cand)
        if d == outdir or not d.parent.exists():
            continue
        try:
            d.mkdir(parents=True, exist_ok=True)
            for n in names:
                src = outdir / n
                if src.is_file():
                    (d / n).write_bytes(src.read_bytes())
            done.append(str(d))
        except OSError:
            continue
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="平台评测入口：/input → /app/output/result.json")
    ap.add_argument("--input", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    indir = Path(a.input) if a.input else _pick(Path("/input"), INPUT_ROOTS)
    explicit_out = bool(a.out)
    outdir = Path(a.out) if explicit_out else _pick_output(Path("/app/output"))
    res = run(indir, outdir)
    if not explicit_out:
        _mirror(outdir, ("result.json", "segments.json", "worksheet.md"))
    st = res.get("stats") or {}
    print(f"  输入 {indir}  →  输出 {outdir}")
    print(f"✓ status={res.get('status')}  segment {st.get('segments')}  "
          f"已译 {st.get('translated')}  问题 {st.get('issues')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
