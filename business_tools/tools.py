"""Business rules for indicator review, abnormal aggregation and trends."""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from importlib.util import module_from_spec, spec_from_file_location

from .catalog import CN, DISCLAIMER, category, explanation, indicator_id, name_key
from .extraction import URINE_TESTS, qualitative_code, report_extract

# Reuse the project comparator and versioned reference data.
spec = spec_from_file_location("medical_reference_rules", CN / "interpret.py")
reference_rules = module_from_spec(spec)
spec.loader.exec_module(reference_rules)
interpret = reference_rules.interpret


def unit_name(unit):
    unit = reference_rules.unit_name(unit)
    if unit.startswith(("x10^", "X10^", "*10^")):
        unit = unit[1:]
    return unit


ABNORMAL = {"low", "high", "abnormal"}
SEVERITY = {"critical": "危急值", "moderate": "中度异常", "mild": "轻度异常",
            "ungraded": "异常程度待核对", "within": "区间内", "review": "待核对"}
ORDER = ["critical", "moderate", "mild", "ungraded"]
BANDS = Decimal("0.20")



def compare_urine_qualitative(indicator, flag):
    observed = qualitative_code(indicator.get("value"))
    reference = qualitative_code(indicator.get("reference"))
    if reference != "negative" or observed not in {"negative", "positive"}:
        return {"status": "review", "label": "待核对", "reason": "需要明确的定性结果与报告阴性参考"}
    status = "within" if observed == "negative" else "abnormal"
    if flag in {"↑", "H", "↓", "L"} and (status == "within" or flag in {"↓", "L"}):
        return {"status": "review", "label": "待核对", "reason": "定性结果与报告标记不一致"}
    return {"status": status, "label": "符合报告阴性参考" if status == "within" else "阳性，偏离报告阴性参考",
            "source": {"type": "report"}, "result": observed, "reference": reference}

def indicator_interpret(indicator: dict, user_info: dict) -> dict:
    name = str(indicator.get("name", "")).strip()
    item = indicator_id(name)
    group, department = category(item)
    flag = indicator.get("report_flag")
    verified = not indicator.get("needs_confirmation") and not indicator.get("flag_conflict")
    critical = indicator.get("critical_reported") is True and verified
    if not verified or not name:
        comparison = {"status": "review", "label": "待核对", "reason": "请先核对抽取字段及原报告标记"}
    elif item in URINE_TESTS and qualitative_code(indicator.get("value")):
        comparison = compare_urine_qualitative(indicator, flag)
    else:
        comparison = interpret(
            name, indicator.get("value"), unit_name(indicator.get("unit") or ""),
            reference=indicator.get("reference"), reference_unit=(unit_name(indicator["reference_unit"]) if indicator.get("reference_unit") else None),
            report_flag=flag, age=user_info.get("age"), sex=user_info.get("sex"),
            pregnant=user_info.get("pregnant"), specimen=indicator.get("specimen"),
            method=indicator.get("method"), report_date=user_info.get("report_date"),
            verified_standards=user_info.get("verified_standards") or (),
        )
    status = comparison["status"]
    ratio = None
    if status in {"low", "high"}:
        bound = comparison["interval"]["upper" if status == "high" else "lower"]
        boundary = Decimal(bound)
        if boundary:
            ratio = abs(Decimal(comparison["value"]) - boundary) / abs(boundary)
    if critical:
        severity = "critical"
    elif status in ABNORMAL:
        severity = "ungraded" if ratio is None else ("moderate" if ratio >= BANDS else "mild")
    else:
        severity = status

    evidence = explanation(item)
    return {"name": name, "code": item, "group": group, "department": department,
            "status": status, "comparison": comparison, "severity": severity,
            "severity_label": SEVERITY[severity],
            "relative_deviation": str(ratio.quantize(Decimal("0.0001"))) if ratio is not None else None,
            "critical_reported": critical, "report_flag": flag, "explanation": evidence,
            "explanation_note": None if evidence else "未检索到该指标的权威解读，建议咨询专业医生",
            "follow_up": "报告标有危急值，建议尽快联系出具报告的机构并就医" if critical else None,
            "reference_scope": {"sex": user_info.get("sex"), "age": user_info.get("age"),
                                "pregnant": user_info.get("pregnant")},
            "disclaimer": DISCLAIMER}


def abnormal_aggregate(abnormal_list: list) -> dict:
    rows = []
    for item in abnormal_list:
        severity = item.get("severity")
        if item.get("critical_reported") is True and severity == "critical":
            rows.append(item)
        elif severity in ("mild", "moderate", "ungraded") and item.get("status") in ABNORMAL:
            rows.append(item)
    rows.sort(key=lambda row: ORDER.index(row["severity"]))
    grouped = {}
    for index, row in enumerate(rows):
        group, department = category(indicator_id(row.get("name", "")))
        info = grouped.setdefault(group, {"group": group, "department": department,
                                         "indices": [], "possible_explanations": []})
        info["indices"].append(index)
        evidence = row.get("explanation")
        if evidence and not any(e["source_id"] == evidence["source_id"] for e in info["possible_explanations"]):
            info["possible_explanations"].append(evidence)
    counted = Counter(row["severity"] for row in rows)
    review = [row for row in abnormal_list if row.get("status") == "review"
              and row.get("critical_reported") is not True]
    return {"items": rows, "count": len(rows),
            "by_severity": {key: counted[key] for key in ORDER},
            "by_system": list(grouped.values()), "needs_review": review,
            "urgent_message": "报告存在危急值，建议尽快就医" if counted["critical"] else None,
            "visit_notes": "就诊时可携带本次及历次报告、既往用药清单，供医生核对检测条件和变化。",
            "disclaimer": DISCLAIMER}


def comparable_value(item, code):
    flag = str(item.get("value", "")).strip()
    if item.get("needs_confirmation") or flag.startswith(("<", ">", "≤", "≥")):
        return None, None
    try:
        value = Decimal(flag)
    except InvalidOperation:
        return None, None
    unit = unit_name(item.get("unit") or "")
    if not value.is_finite() or value < 0 or not unit:
        return None, None
    if code == "HCT" and unit == "%":
        return value / 100, "L/L"
    if code == "HGB" and unit == "g/dL":
        return value * 10, "g/L"
    return value, unit


def qualifier(item, code):
    if code != "GLU":
        return None
    if item.get("collection_context"):
        return item["collection_context"]
    name = name_key(item.get("name", ""))
    return "fasting" if "空腹" in name or name == "FPG" else "unknown"


def history_compare(reports: list) -> dict:
    if len(reports) < 2:
        raise ValueError("至少需要两份不同时期的报告")
    subjects = {report["subject_id"] for report in reports if report.get("subject_id")}
    if len(subjects) > 1 or (subjects and any(not report.get("subject_id") for report in reports)):
        raise ValueError("请确认报告均为同一人的记录")
    try:
        ordered = sorted((date.fromisoformat(report["report_date"]), i, report)
                         for i, report in enumerate(reports))
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError("请为每份报告填写 YYYY-MM-DD 体检日期") from exc
    if len({day for day, _, _ in ordered}) != len(ordered):
        raise ValueError("报告日期重复，请先核对每期报告")
    series = defaultdict(dict)
    report_dates = [day.isoformat() for day, _, _ in ordered]
    for day, _, report in ordered:
        info = {**(report.get("user_info") or {}), "report_date": day.isoformat()}
        for item in report.get("items", []):
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            code = indicator_id(name)
            key = (code or name_key(name), qualifier(item, code))
            index = day.isoformat()
            if index in series[key]:
                series[key][index] = {"date": index, "status": "review", "reason": "同一期存在多条同名结果"}
                continue
            value, unit = comparable_value(item, code)
            reading = indicator_interpret(item, info)
            series[key][index] = {"date": index, "value": str(value) if value is not None else None,
                                  "unit": unit, "status": reading["status"], "name": name,
                                  "specimen": item.get("specimen"), "method": item.get("method")}
    comparisons = []
    for (code, context), points in series.items():
        values = [points.get(day, {"date": day, "status": "missing"}) for day in report_dates]
        usable = [point for point in values if point.get("value") is not None]
        units = {point["unit"] for point in usable}
        methods = {point.get("method") for point in usable if point.get("method")}
        specimens = {point.get("specimen") for point in usable if point.get("specimen")}
        comparable = len(usable) >= 2 and len(units) == 1 and len(methods) <= 1 and len(specimens) <= 1
        if context == "unknown":
            comparable = False
        changes = []
        if comparable:
            for before, after in zip(values, values[1:]):
                if before.get("value") is None or after.get("value") is None:
                    continue
                initial, latest = Decimal(before["value"]), Decimal(after["value"])
                delta = latest - initial
                changes.append({"from": before["date"], "to": after["date"],
                                "difference": str(delta),
                                "percent": str((100 * delta / initial).quantize(Decimal("0.01")))
                                if initial else None})
        deltas = [Decimal(change["difference"]) for change in changes]
        if not deltas:
            trend = "无对比数据"
        elif len(changes) != len(usable) - 1:
            trend = "数据不连续"
        elif usable[-1]["date"] == report_dates[-1] and values[-2]["status"] in ABNORMAL and values[-1]["status"] == "within":
            trend = "恢复至报告参考区间"
        elif all(delta == 0 for delta in deltas):
            trend = "持平"
        elif all(delta >= 0 for delta in deltas):
            trend = "持续升高" if len(deltas) >= 2 else "升高"
        elif all(delta <= 0 for delta in deltas):
            trend = "持续降低" if len(deltas) >= 2 else "降低"
        else:
            trend = "波动"
        streak, longest = 0, 0
        for point in values:
            streak = streak + 1 if point["status"] in ABNORMAL and point.get("value") is not None else 0
            longest = max(streak, longest)
        attention = longest >= 2
        comparisons.append({"code": code, "collection_context": context, "points": values,
                            "trend": trend, "adjacent_changes": changes, "attention": attention,
                            "max_consecutive_abnormal": longest,
                            "tracking_note": "连续异常，请携带历次报告咨询医生" if attention
                            else "跨期比较请核对标本、单位、检测方法及采样条件"})
    return {"report_dates": report_dates, "comparisons": comparisons, "disclaimer": DISCLAIMER}
