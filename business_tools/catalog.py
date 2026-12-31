"""Shared indicator identity and sourced education for the business tools."""
import csv
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
CN = ROOT / "medical_sources/cn_reference"
DISCLAIMER = "本工具仅供健康科普参考，不构成医疗诊断与治疗建议"
GROUPS = {
    "血液系统": ("血液科", "WBC NEUT# LYMPH# EOS# BASO# MONO# NEUT% LYMPH% EOS% BASO% MONO% RBC HGB HCT MCV MCH MCHC PLT RDW FERRITIN FE ESR TIBC"),
    "肝胆系统": ("消化内科", "ALT AST ALP GGT TBIL DBIL ALB TP GLB A/G PA"),
    "肾脏与泌尿系统": ("肾内科", "UREA BUN CREA EGFR UACR UA UPRO UBLD UGLU"),
    "内分泌与代谢": ("内分泌科", "GLU HBA1C TSH T4 FT4 T3 FT3 TC LDL-C HDL-C TG CA IP MG"),
    "电解质与炎症": ("全科医学科", "NA K CL CRP"),
}
EXTRA = {
    "K": "血钾", "NA": "血钠", "CL": "血氯",
    "HGB": "血红蛋白浓度", "HCT": "红细胞压积", "PLT": "血小板", "ALT": "谷丙转氨酶",
    "AST": "谷草转氨酶", "BUN": "尿素氮|血尿素氮", "EGFR": "估算肾小球滤过率",
    "UACR": "尿白蛋白肌酐比|尿微量白蛋白肌酐比", "UA": "尿酸|血尿酸",
    "UPRO": "尿蛋白|PRO", "UBLD": "尿潜血|尿隐血|BLD", "UGLU": "尿糖",
    "GLU": "血糖|空腹血糖|葡萄糖|空腹血葡萄糖|FPG",
    "HBA1C": "糖化血红蛋白", "TSH": "促甲状腺激素", "FT4": "游离甲状腺素",
    "T4": "总甲状腺素|总T4|甲状腺素", "TC": "总胆固醇|胆固醇",
    "LDL-C": "低密度脂蛋白胆固醇|LDL", "HDL-C": "高密度脂蛋白胆固醇|HDL",
    "TG": "甘油三酯", "RDW": "红细胞分布宽度", "FERRITIN": "铁蛋白",
    "ESR": "血沉|红细胞沉降率", "TIBC": "总铁结合力", "NEUT%": "中性粒细胞百分比",
    "LYMPH%": "淋巴细胞百分比", "CA": "血清总钙|总钙",
}
CARD_IDS = {
    "ALB":"001", "ALP":"002", "ALT":"003", "AST":"004", "TBIL":"005", "DBIL":"005",
    "GLU":"006", "UBLD":"007", "BUN":"008", "CRP":"009", "CA":"010",
    "TC":"011", "LDL-C":"011", "HDL-C":"011", "CREA":"013", "ESR":"014", "EGFR":"015",
    "FERRITIN":"017", "GGT":"018", "UGLU":"019", "HCT":"020", "HBA1C":"021", "HGB":"022",
    "FE":"024", "TIBC":"024", "MCV":"026", "UACR":"027", "PLT":"028", "K":"029",
    "UPRO":"030", "RDW":"031", "RBC":"033", "MCH":"034", "MCHC":"034", "NA":"035",
    "T4":"036", "FT4":"036", "TP":"037", "GLB":"037", "A/G":"037", "TG":"038",
    "TSH":"039", "UA":"040", "WBC":"042",
}


def normalized(text):
    return unicodedata.normalize("NFKC", str(text)).strip()


def name_key(text):
    return re.sub(r"\s+", "", normalized(text)).upper()


@lru_cache(maxsize=1)
def aliases():
    result = {}
    with (CN / "intervals.tsv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            for name in [row["item"], *row["aliases"].split("|")]:
                result[name_key(name)] = row["item"]
    for item, names in EXTRA.items():
        for name in [item, *names.split("|")]:
            result[name_key(name)] = item
    return result


def indicator_id(name):
    key = name_key(name)
    known = aliases()
    if key in known:
        return known[key]
    match = re.fullmatch(r"(.+)\(([^()]+)\)", key)
    if match and known.get(match[1]) == known.get(match[2]):
        return known.get(match[1])
    return None


def category(item):
    for group, (department, items) in GROUPS.items():
        if item in items.split():
            return group, department
    return "其他", "全科医学科"


@lru_cache(maxsize=1)
def cards():
    with (ROOT / "medical_sources/sources.jsonl").open(encoding="utf-8-sig") as f:
        return {row["编号"]: row for row in map(json.loads, f)}


def explanation(item):
    row = cards().get("LAB" + CARD_IDS.get(item, ""))
    if row is None:
        return None
    return {"text": row["中文摘要"], "source_id": row["编号"], "title": row["原文标题"],
            "publisher": row["发布或收录机构"], "url": row["原文链接"], "section": row["原文章节"],
            "sex_scope": row["性别及生理状态"], "age_scope": row["年龄口径"]}
