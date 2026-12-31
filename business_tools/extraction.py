"""Local PDF and image extraction, with explicit field review."""
from datetime import date
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from .catalog import category, indicator_id, normalized
from deepseek_service import complete

LIMIT = 10 * 1024 * 1024
MAX_PAGES = 20
NUM = r"[<>≤≥]?\s*[0-9]+(?:\.[0-9]+)?"
REF = r"(?:[0-9]+(?:\.[0-9]+)?\s*[-~～–—至]\s*[0-9]+(?:\.[0-9]+)?|[<>≤≥]=?\s*[0-9]+(?:\.[0-9]+)?)"
UNIT = (r"(?:[x×*]?10\^?(?:3|6|9|12)/[uμµ]?[Ll]|[A-Za-zμµ][A-Za-z0-9μµ.]*"
        r"(?:/[A-Za-zμµ][A-Za-z0-9μµ.^]*){0,2}|%|1|秒|次/分)")
FLAG = r"(?:危急值|CRITICAL|[↑↓]|(?<!\S)[HL](?!\S))"
ROW = re.compile(
    rf"^(?P<name>.+?)\s+(?P<value>{NUM})\s*(?P<flag1>{FLAG})?\s*"
    rf"(?P<unit>{UNIT})(?=\s|$)\s*(?P<flag2>{FLAG})?\s*"
    rf"(?P<reference>{REF})?\s*(?P<flag3>{FLAG})?$", re.I
)
REVERSED = re.compile(
    rf"^(?P<name>.+?)\s+(?P<value>{NUM})\s*(?P<flag1>{FLAG})?\s+"
    rf"(?P<reference>{REF})\s+(?P<unit>{UNIT})(?=\s|$)\s*(?P<flag2>{FLAG})?$", re.I
)
URINE_TESTS = {"UPRO", "UBLD", "UGLU"}
QUAL = r"(?:阴性\(-\)|阳性\(\+\)|阴性|阳性|弱阳性|NEG|POS|[1-4]\+|\+{1,4}|-|±)"
QUAL_ROW = re.compile(rf"^(?P<name>.+?)\s+(?P<value>{QUAL})(?:\s+(?P<reference>{QUAL}))?\s*(?P<flag>[↑↓])?$", re.I)


def qualitative_code(value):
    value = normalized(value).upper()
    if value in {"阴性", "阴性(-)", "NEG", "-"}:
        return "negative"
    if value in {"阳性", "阳性(+)", "POS"} or re.fullmatch(r"[1-4]\+|\+{1,4}", value):
        return "positive"
    return "equivocal" if value in {"±", "弱阳性"} else None


PII = re.compile(r"姓名|身份证|证件号码|手机号|联系电话|住址|地址|患者编号|病历号|条码|医院编号|出生日期|(?i:\b(?:patient name|full name|phone|address|patient id)\s*[:：])|\b1[3-9]\d{9}\b|\b\d{17}[0-9Xx]\b")
HEADER = re.compile(r"^(?:序号\s*)?(?:检验)?项目(?:名称)?\s+(?:结果|检测结果|数值|测定值)")
DATE = re.compile(r"(?:体检日期|体检时间|报告日期|报告时间|检验日期)\s*[:：]?\s*(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})")
META = re.compile(r"性别|年龄|体检日期|体检时间|报告日期|报告时间|检验日期|审核|医生|签名")
KNOWN_SECTIONS = {"血常规", "肝功能", "肾功能", "尿常规", "血脂", "甲状腺功能", "血糖", "电解质"}


def run(command):
    if not shutil.which(command[0]):
        raise RuntimeError(f"缺少系统工具 {command[0]}")
    try:
        return subprocess.run(command, capture_output=True, check=True, timeout=45).stdout
    except (subprocess.SubprocessError, OSError) as exc:
        raise RuntimeError(f"{command[0]} 无法处理该 PDF，请检查文件完整性或手动补录") from exc


@lru_cache(maxsize=1)
def ocr_reader():
    directory = Path(__file__).resolve().parent / ".ocr-deps"
    if directory.is_dir():
        sys.path.insert(0, str(directory))
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise RuntimeError("OCR 依赖不可用，请按 README 安装或手动补录") from exc
    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=2)


def image_lines(path):
    from PIL import Image
    with Image.open(path) as image:
        if image.width * image.height > 30_000_000:
            raise ValueError("图像像素过多，请缩小图片")
    hits, _ = ocr_reader()(str(path))
    boxes = []
    for points, text, score in hits or []:
        x = min(point[0] for point in points)
        y_low = min(point[1] for point in points)
        y_high = max(point[1] for point in points)
        boxes.append(((y_low + y_high) / 2, x, max(y_high - y_low, 1), text, float(score)))
    rows = []
    for y, x, height, text, score in sorted(boxes):
        if rows and abs(y - rows[-1][0]) <= 0.45 * min(height, rows[-1][1]):
            rows[-1][2].append((x, text, score))
        else:
            rows.append((y, height, [(x, text, score)]))
    for _, _, cells in rows:
        yield "  ".join(cell[1] for cell in sorted(cells)), min(cell[2] for cell in cells)


def pages(path):
    if path.suffix.lower() != ".pdf":
        yield 1, "ocr", image_lines(path)
        return
    output = run(["pdfinfo", str(path)]).decode(errors="replace")
    count = re.search(r"(?m)^Pages:\s+(\d+)", output)
    if not count or int(count[1]) > MAX_PAGES:
        raise ValueError(f"PDF 页数需在 1–{MAX_PAGES} 页之间")
    body = run(["pdftotext", "-layout", str(path), "-"]).decode("utf-8", errors="replace")
    lines = body.split("\f")
    for index in range(int(count[1])):
        page = lines[index] if index < len(lines) else ""
        if any(parse_line(normalized(line)) for line in page.splitlines()):
            yield index + 1, "pdf_text", ((line, 1.0) for line in page.splitlines())
        else:
            with TemporaryDirectory() as tmp:
                image = Path(tmp) / "page"
                try:
                    run(["pdftoppm", "-f", str(index + 1), "-l", str(index + 1), "-scale-to",
                         "2600", "-png", "-singlefile", str(path), str(image)])
                    yield index + 1, "ocr", image_lines(image.with_suffix(".png"))
                except RuntimeError:
                    if not page.strip():
                        raise
                    yield index + 1, "pdf_text", ((line, 1.0) for line in page.splitlines())


def parse_line(line):
    line = re.sub(r"^\d+[.、]?\s+(?=[^\d\s])", "", line.strip())
    line = re.sub(r"([\u4e00-\u9fa5)])(?=[0-9]+(?:\.[0-9]+)?\s+(?:[A-Za-z%μ]|×))", r"\1 ", line)
    line = re.sub(r"^(.*?)[：:]\s*(?=[<≤>≥]?\s*\d)", r"\1 ", line)
    line = re.sub(rf"\(({REF})\)(?=\s|$)", r"\1", line)
    qualitative = QUAL_ROW.fullmatch(line)
    if qualitative and indicator_id(qualitative["name"]) in URINE_TESTS:
        return {"name": qualitative["name"], "value": qualitative["value"], "unit": None,
                "reference": qualitative["reference"], "report_flag": qualitative["flag"],
                "critical_reported": False, "flag_conflict": False}
    match = ROW.fullmatch(line) or REVERSED.fullmatch(line)
    if not match:
        return None
    fields = match.groupdict()
    name = fields["name"].strip()
    if len(name) > 55 or not re.match(r"^[\wγβ][\w /%#().γβ\-]*$", name):
        return None
    flags = {fields[key].upper() for key in ("flag1", "flag2", "flag3") if fields.get(key)}
    directions = {"↑" if flag == "H" else "↓" if flag == "L" else flag for flag in flags}
    critical = bool(directions & {"危急值", "CRITICAL"})
    directions -= {"危急值", "CRITICAL"}
    return {"name": name, "value": fields["value"].replace(" ", ""), "unit": fields["unit"],
            "reference": fields.get("reference"), "report_flag": next(iter(directions)) if len(directions) == 1 else None,
            "critical_reported": critical, "flag_conflict": len(directions) > 1}



def external_candidate(line):
    """Restrict external input to a recognized lab label and report field tokens."""
    match = re.fullmatch(r"(?:检测项目\s+)?([^\d:：]+?)\s+((?:结果\s+)?\d.*)", line)
    if not match or PII.search(line) or not indicator_id(match[1]):
        return False
    # After the known indicator, accept only shape-checked laboratory field tokens.
    suffix = match[2]
    suffix = re.sub(r"结果|单位|参考(?:区间|范围)?", " ", suffix)
    return bool(re.fullmatch(r"[0-9\s().%/<>≤≥=+~～–—^×*uμµx↑↓LlgdpmUnfFmol-]+", suffix))


def recover(line):
    """The API proposes only copied fields from an eligible, explicitly enabled row."""
    if not external_candidate(line):
        return None
    message = complete([
        {"role": "system", "content": "从单行检验记录原样复制字段。输出 JSON 对象，键 name,value,unit,reference 均为字符串，缺字段填空，不得推断。"},
        {"role": "user", "content": line},
    ], max_tokens=180, json_mode=True)
    try:
        fields = json.loads(message.get("content"))
    except (ValueError, TypeError):
        return None
    if not isinstance(fields, dict):
        return None
    keys = ("name", "value", "unit", "reference")
    if any(not isinstance(fields.get(key), str) for key in keys):
        return None
    if not indicator_id(fields["name"]) or not fields["value"] or not fields["unit"]:
        return None
    if any(fields[key] and fields[key] not in line for key in keys):
        return None
    if (not re.fullmatch(NUM, fields["value"]) or not re.fullmatch(UNIT, fields["unit"])
            or (fields["reference"] and not re.fullmatch(REF, fields["reference"]))):
        return None
    return {key: fields[key] or None for key in keys}


def report_extract(file_path: str) -> dict:
    path = Path(file_path).resolve()
    if path.suffix.lower() not in {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}:
        raise ValueError("仅支持 PDF 或常见图片格式")
    if not path.is_file() or not 0 < path.stat().st_size <= LIMIT:
        raise ValueError("文件不存在、为空，或超过 10 MB 的上限")
    items, unresolved, warnings = [], [], []
    dates, ages, sexes = set(), set(), set()
    attempts = 0
    for page, method, lines in pages(path):
        section = None
        for line_no, (raw, confidence) in enumerate(lines, 1):
            line = normalized(raw)
            if not line:
                continue
            if confidence >= 0.8:
                for match in DATE.finditer(line):
                    try:
                        dates.add(date(*(int(part) for part in match.groups())).isoformat())
                    except ValueError:
                        warnings.append("报告日期格式需要核对")
                if match := re.search(r"年龄\s*[:：]?\s*(\d{1,3})(?!\d)\s*岁?", line):
                    if int(match[1]) <= 130 and not re.search(r"年龄.*(?:月龄|个月|天)", line):
                        ages.add(int(match[1]))
                if match := re.search(r"性别\s*[:：]?\s*([男女])", line):
                    sexes.add({"男": "male", "女": "female"}[match[1]])
            if PII.search(line) or META.search(line) or HEADER.search(line):
                continue
            if line in KNOWN_SECTIONS:
                section = line
                continue
            item = parse_line(line)
            origin = method
            if item is None and len(line) <= 220 and re.search(r"\d", line) and re.match(r"^[a-zA-Z\u4e00-\u9fa5]", line):
                attempts += 1
                if attempts <= 3 and os.getenv("REPORT_EXTRACT_LLM") == "1" and external_candidate(line):
                    try:
                        item = recover(line)
                    except (RuntimeError, ImportError, OSError, ValueError):
                        if "字段补全不可用，请手动补录" not in warnings:
                            warnings.append("字段补全不可用，请手动补录")
                if item is None:
                    unresolved.append({"page": page, "line": line_no, "reason": "无法可靠拆分检验字段"})
                    continue
                origin, confidence = "llm_candidate", min(0.79, confidence)
            if item is None:
                continue
            code = indicator_id(item["name"])
            review = confidence < 0.8 or not code or bool(item.get("flag_conflict"))
            if method == "ocr" and item.get("critical_reported"):
                review = True
            item.update(code=code, group=section or category(code)[0], confidence=round(confidence, 3),
                        needs_confirmation=review, extraction_method=origin, page=page, line=line_no,
                        fields_to_confirm=["name", "value", "unit", "reference", "report_flag"] if review else [])
            items.append(item)
    if any(len(values) > 1 for values in (dates, ages, sexes)):
        warnings.append("报告人口学字段或日期出现多种取值，请核对")
    groups = {}
    for index, item in enumerate(items):
        groups.setdefault(item["group"], []).append(index)
    total = len(items) + len(unresolved)
    failed = len(unresolved) + sum(item["needs_confirmation"] for item in items)
    rate = failed / total if total else 1.0
    if rate > 0.3:
        warnings.append("报告解析不完全，请手动补录关键指标")
    return {"items": items, "groups": groups, "unresolved": unresolved, "failure_rate": round(rate, 4),
            "warnings": warnings, "report_date": next(iter(dates)) if len(dates) == 1 else None,
            "user_info": {"age": next(iter(ages)) if len(ages) == 1 else None,
                          "sex": next(iter(sexes)) if len(sexes) == 1 else None},
            "display_label": "演示数据，仅供参考"}
