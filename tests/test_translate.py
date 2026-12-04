#!/usr/bin/env python3
"""paper-translate 回归测试：切段粒度、页码锚点、四类核验、缺译与失败路径。

    python tests/test_translate.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_HERE))

import extract  # noqa: E402
import make_sample_pdf  # noqa: E402
import run_case  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="paper_translate_test_"))
PDF = _TMP / "sample.pdf"
GLOSSARY = {"儿童导向语": ["儿向语", "儿童指向语"]}


def setUpModule() -> None:
    _TMP.mkdir(parents=True, exist_ok=True)
    make_sample_pdf.build(PDF, n_cols=2)


class T1Segments(unittest.TestCase):
    def setUp(self) -> None:
        self.raw = extract.extract_pdf(PDF)
        self.segs = run_case._segments(self.raw)

    def test_segments_exist(self) -> None:
        self.assertGreater(len(self.segs), 3)

    def test_every_segment_has_page(self) -> None:
        for s in self.segs:
            self.assertIsNotNone(s["page"], f"{s['seg_id']} 缺页码锚点")

    def test_seg_id_unique(self) -> None:
        ids = [s["seg_id"] for s in self.segs]
        self.assertEqual(len(ids), len(set(ids)))

    def test_not_split_by_layout_line(self) -> None:
        # 版式行通常十几词；若按行切，段会碎得离谱
        avg = sum(len(s["source"]) for s in self.segs) / len(self.segs)
        self.assertGreater(avg, 80, "段太碎，说明按版式行切了而不是按语义切")

    def test_front_matter_excluded(self) -> None:
        for s in self.segs:
            self.assertNotEqual((s["section"] or "").strip().lower(), "_front")

    def test_split_numbered_subheading_not_left_in_body(self) -> None:
        self.assertTrue(any("3.1" in s["section"] for s in self.segs))
        self.assertFalse(any(s["source"].startswith("3.1 ") for s in self.segs))

    def test_segment_tracks_page_per_sentence(self) -> None:
        raw = {
            "sections": [{
                "heading": "1 Introduction",
                "page_start": 1,
                "page_end": 2,
                "text": "A. B.",
                "_page_texts": [
                    {"page": 1, "text": ("A" * 181) + "."},
                    {"page": 2, "text": ("B" * 181) + "."},
                ],
            }]
        }
        segs = run_case._segments(raw)
        self.assertEqual([(s["page"], s["page_end"]) for s in segs], [(1, 1), (2, 2)])


class T2Checks(unittest.TestCase):
    def test_number_loss(self) -> None:
        issues = run_case._check_segment("Accuracy rises to 87.4% here.", "准确率提升到 87%。", GLOSSARY)
        self.assertTrue(any("数值丢失" in x for x in issues))

    def test_number_extra(self) -> None:
        issues = run_case._check_segment("Accuracy rises.", "准确率提升到 87.4%。", GLOSSARY)
        self.assertTrue(any("多出" in x for x in issues))

    def test_citation_loss(self) -> None:
        issues = run_case._check_segment("As shown before [12].", "如前所述。", GLOSSARY)
        self.assertTrue(any("引用" in x for x in issues))

    def test_percentage_points_not_percent(self) -> None:
        """「12.6 个百分点」忠实译出时不该报数值丢失，也不该被当成 12.6%。"""
        issues = run_case._check_segment(
            "It cut unsupported claims by 12.6 percentage points.",
            "把没有依据的论断减少了 12.6 个百分点。", GLOSSARY)
        self.assertFalse(any("数值" in x for x in issues), issues)

    def test_percentage_points_still_caught_when_dropped(self) -> None:
        issues = run_case._check_segment(
            "It cut unsupported claims by 12.6 percentage points.",
            "把没有依据的论断减少了很多。", GLOSSARY)
        self.assertTrue(any("数值丢失" in x for x in issues))

    def test_percent_unit_mismatch_detected(self) -> None:
        """把百分点写成百分比是要报的：单位变了，结论强度就变了。"""
        issues = run_case._check_segment(
            "It cut unsupported claims by 12.6 percentage points.",
            "把没有依据的论断减少了 12.6%。", GLOSSARY)
        self.assertTrue(any("数值" in x for x in issues), issues)

    def test_negation_loss(self) -> None:
        issues = run_case._check_segment("The effect is not significant.", "效果显著。", GLOSSARY)
        self.assertTrue(any("否定" in x for x in issues))

    def test_negation_kept_is_clean(self) -> None:
        issues = run_case._check_segment("The effect is not significant.", "该效应不显著。", GLOSSARY)
        self.assertFalse(any("否定" in x for x in issues))

    def test_hedge_loss(self) -> None:
        issues = run_case._check_segment(
            "This may reduce errors.", "这会减少错误。", GLOSSARY)
        self.assertTrue(any("限定语气" in x for x in issues))

    def test_hedge_kept_is_clean(self) -> None:
        issues = run_case._check_segment(
            "This may reduce errors.", "这可能减少错误。", GLOSSARY)
        self.assertFalse(any("限定语气" in x for x in issues))

    def test_term_variant_flagged(self) -> None:
        issues = run_case._check_segment("Child-directed speech helps.", "儿向语有帮助。", GLOSSARY)
        self.assertTrue(any("术语" in x for x in issues))

    def test_term_canonical_is_clean(self) -> None:
        issues = run_case._check_segment("Child-directed speech helps.", "儿童导向语有帮助。", GLOSSARY)
        self.assertFalse(any("术语" in x for x in issues))

    def test_clean_translation_no_issue(self) -> None:
        src = "Accuracy rises to 87.4% [12]."
        dst = "准确率提升到 87.4% [12]。"
        self.assertEqual(run_case._check_segment(src, dst, GLOSSARY), [])


class T3Run(unittest.TestCase):
    def _case(self, with_pdf: bool = True) -> Path:
        d = Path(tempfile.mkdtemp(dir=_TMP))
        (d / "case.json").write_text(
            json.dumps({"case_id": "tr-1", "output_contract": {"segments": "", "sources": ""}}),
            encoding="utf-8")
        (d / "glossary.csv").write_text(
            "标准译名,变体1\n儿童导向语,儿向语\n", encoding="utf-8")
        if with_pdf:
            (d / "paper.pdf").write_bytes(PDF.read_bytes())
        return d

    def test_no_pdf_fails_honestly(self) -> None:
        case = self._case(with_pdf=False)
        res = run_case.run(case, case / "out")
        self.assertEqual(res["status"], "failed")
        self.assertTrue(res["error"])

    def test_worksheet_written(self) -> None:
        case = self._case()
        out = case / "out"
        run_case.run(case, out)
        self.assertTrue((out / "worksheet.md").is_file())

    def test_segments_json_written(self) -> None:
        case = self._case()
        out = case / "out"
        res = run_case.run(case, out)
        data = json.loads((out / "segments.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data), res["stats"]["segments"])
        self.assertTrue(all("page" in segment for segment in data))

    def test_glossary_loaded(self) -> None:
        case = self._case()
        res = run_case.run(case, case / "out")
        self.assertIn("儿童导向语", res["glossary"])

    def test_partial_when_untranslated(self) -> None:
        case = self._case()
        res = run_case.run(case, case / "out")
        self.assertEqual(res["status"], "partial")
        self.assertTrue(res["uncertainty"])

    def test_ok_when_all_translated(self) -> None:
        case = self._case()
        out = case / "out"
        first = run_case.run(case, out)
        ids = [s["seg_id"] for s in first["segments"]]
        (out / "translations.json").write_text(
            json.dumps({i: "这是译文，保留数字 1。" for i in ids}, ensure_ascii=False),
            encoding="utf-8")
        res = run_case.run(case, out)
        self.assertIn(res["status"], ("ok", "partial"))
        self.assertEqual(res["stats"]["translated"], len(ids))

    def test_contract_echoed(self) -> None:
        case = self._case()
        res = run_case.run(case, case / "out")
        self.assertIn("output_contract_echo", res)
        for k in ("segments", "sources"):
            self.assertIn(k, res["output_contract_echo"])


class T4Mirror(unittest.TestCase):
    """平台扫的是 /app/outputs 与 /workspace/outputs，交付物必须镜像过去。"""

    def _roots(self):
        base = Path(tempfile.mkdtemp(prefix="pt_mirror_"))
        main = base / "app" / "output"
        alt1 = base / "app" / "outputs"
        alt2 = base / "workspace" / "outputs"
        for d in (main, alt1.parent, alt2.parent):
            d.mkdir(parents=True, exist_ok=True)
        return main, alt1, alt2

    def test_mirrored_to_other_roots(self) -> None:
        main, alt1, alt2 = self._roots()
        main.mkdir(parents=True, exist_ok=True)
        (main / "result.json").write_text('{"status":"ok"}', encoding="utf-8")
        done = run_case._mirror(main, ("result.json",), (str(main), str(alt1), str(alt2)))
        self.assertEqual(len(done), 2)
        self.assertTrue((alt1 / "result.json").is_file())
        self.assertEqual((alt2 / "result.json").read_text(encoding="utf-8"), '{"status":"ok"}')

    def test_missing_parent_skipped(self) -> None:
        main, _, _ = self._roots()
        main.mkdir(parents=True, exist_ok=True)
        (main / "result.json").write_text("{}", encoding="utf-8")
        ghost = main.parent / "nodir" / "deep"
        self.assertEqual(run_case._mirror(main, ("result.json",), (str(ghost),)), [])
        self.assertFalse(ghost.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
