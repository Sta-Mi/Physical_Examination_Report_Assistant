import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from business_tools import abnormal_aggregate, dispatch, history_compare, indicator_interpret, report_extract
from business_tools.extraction import parse_line


def sample(name="血红蛋白", value="155", unit="g/L", reference="130–175", **extra):
    return {"name": name, "value": value, "unit": unit, "reference": reference, **extra}


def write_pdf(path, lines):
    """Make a synthetic one-page text PDF without external Python packages."""
    content = ("BT /F1 15 Tf 35 760 Td " + " ".join(
        f"({line}) Tj 0 -35 Td" for line in lines
    ) + " ET").encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
        f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(pdf)


class ToolsTests(unittest.TestCase):
    def test_text_report_workflow(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.pdf"
            write_pdf(path, ["HGB  105  g/L  130-175  L", "PLT  118  x10^9/L  125-350  L",
                             "ALT  29  U/L  9-50"])
            report = report_extract(str(path))
        self.assertEqual(len(report["items"]), 3, report)
        results = [indicator_interpret(item, report["user_info"]) for item in report["items"]]
        self.assertEqual([row["status"] for row in results], ["low", "low", "within"])
        self.assertEqual(results[0]["explanation"]["source_id"], "LAB022")
        self.assertEqual(abnormal_aggregate(results)["count"], 2)

    def test_layout_variants(self):
        self.assertEqual(parse_line("白细胞计数 2.7 ↓ 10^9/L 3.5~9.5")["report_flag"], "↓")
        self.assertEqual(parse_line("血红蛋白 110 130～175 g/L L")["reference"], "130～175")
        self.assertTrue(parse_line("血钾 7.5 mmol/L 3.5-5.3 危急值")["critical_reported"])

    def test_qualitative_urine_result(self):
        item = parse_line("尿蛋白 1+ 阴性 ↑")
        result = indicator_interpret(item, {})
        self.assertEqual(result["status"], "abnormal")
        self.assertEqual(result["severity"], "ungraded")
        self.assertEqual(abnormal_aggregate([result])["count"], 1)
        self.assertEqual(indicator_interpret(parse_line("尿蛋白 ± 阴性"), {})["status"], "review")

    def test_priority_critical_and_review(self):
        critical = indicator_interpret(sample("血钾", "7.5", "mmol/L", "3.5–5.3", critical_reported=True), {})
        moderate = indicator_interpret(sample(value="90"), {})
        mild = indicator_interpret(sample(value="120"), {})
        conflict = indicator_interpret(sample(value="120", report_flag="↑"), {})
        ocr_review = indicator_interpret(sample(needs_confirmation=True, critical_reported=True), {})
        aggregate = abnormal_aggregate([mild, conflict, moderate, critical, ocr_review])
        self.assertEqual([row["severity"] for row in aggregate["items"]], ["critical", "moderate", "mild"])
        self.assertEqual(len(aggregate["needs_review"]), 2)
        self.assertTrue(aggregate["urgent_message"])

    def test_ws_t_and_unit_mismatch(self):
        result = indicator_interpret(sample("肌酐", "105", "μmol/L", None, specimen="serum",
                                           method="idms_traceable"),
                                     dict(sex="male", age=60, report_date="2026-12-01",
                                          verified_standards=["404.5-2015"]))
        self.assertEqual(result["comparison"]["source"]["standard"], "WS/T 404.5-2015")
        self.assertEqual(result["status"], "within")
        self.assertEqual(indicator_interpret(sample(unit="g/dL", reference_unit="g/L"), {})["status"], "review")

    def test_trend_alias_units_and_recovery(self):
        reports = [
            {"report_date":"2026-01-01", "items":[sample(value="140")]},
            {"report_date":"2024-01-01", "items":[sample("HGB", "10", "g/dL", "13–17.5")]},
            {"report_date":"2025-01-01", "items":[sample("Hb", "115")]},
        ]
        row = history_compare(reports)["comparisons"][0]
        self.assertTrue(row["attention"])
        self.assertEqual(row["trend"], "恢复至报告参考区间")
        self.assertEqual(row["adjacent_changes"][0]["percent"], "15.00")
        reports[1]["items"][0]["unit"] = "mg/dL"
        self.assertEqual(history_compare(reports)["comparisons"][0]["trend"], "无对比数据")

    def test_history_missing_duplicate_and_subject(self):
        a = {"report_date":"2024-01-01", "items":[sample(), sample()]}
        b = {"report_date":"2025-01-01", "items":[sample()]}
        trend = history_compare([a,b])["comparisons"][0]
        self.assertEqual(trend["points"][0]["status"], "review")
        self.assertFalse(trend["adjacent_changes"])
        with self.assertRaises(ValueError):
            history_compare([a, a])
        with self.assertRaises(ValueError):
            history_compare([{**a, "subject_id":"a"}, {**b, "subject_id":"b"}])

    def test_dispatch_validation(self):
        self.assertFalse(dispatch({"task_type":"history_compare", "params":{"reports":[]}})["success"])
        self.assertFalse(dispatch({"task_type":"report_extract", "params":{"file_path":"fake.docx"}})["success"])

    def test_llm_candidate_requires_confirmation(self):
        from business_tools.extraction import recover
        with patch("business_tools.extraction.complete") as request:
            request.return_value = {"content": '{"name":"白细胞计数","value":"3.2","unit":"10^9/L","reference":"3.5-9.5"}'}
            item = recover("检测项目 白细胞计数 结果 3.2 单位 10^9/L 参考 3.5-9.5")
            self.assertIsNone(recover("姓名：测试甲 手机号：13800000000"))
            self.assertEqual(request.call_count, 1)
        self.assertIsNotNone(item)
        self.assertEqual(item["value"], "3.2")
        item["needs_confirmation"] = True
        self.assertEqual(indicator_interpret(item, {})["status"], "review")

    @unittest.skipUnless(os.getenv("REPORT_OCR_TEST") == "1", "enable local OCR integration")
    def test_image_report_ocr_and_privacy(self):
        from PIL import Image, ImageDraw, ImageFont
        import subprocess
        out = subprocess.check_output(["fc-match", "-f", "%{file}", "Noto Sans CJK SC"]).decode()
        font = ImageFont.truetype(out, 44)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "scan.png"
            image = Image.new("RGB", (1300, 420), "white")
            canvas = ImageDraw.Draw(image)
            for index, line in enumerate([
                "姓名：测试甲    手机号：13800000000",
                "性别：男    年龄：45岁",
                "血红蛋白      110      g/L      130-175",
                "ALT           35       U/L       9-50",
            ]):
                canvas.text((35, 20 + index * 85), line, font=font, fill="black")
            image.save(path)
            report = report_extract(str(path))
            scanned = Path(tmp) / "scan.pdf"
            image.save(scanned, "PDF")
            scanned_report = report_extract(str(scanned))
        self.assertNotIn("测试甲", repr(report))
        self.assertNotIn("13800000000", repr(report))
        self.assertIn("HGB", [row["code"] for row in report["items"]], report)
        self.assertIn("HGB", [row["code"] for row in scanned_report["items"]], scanned_report)
        self.assertEqual(report["user_info"], {"sex": "male", "age": 45})


if __name__ == "__main__":
    unittest.main()
