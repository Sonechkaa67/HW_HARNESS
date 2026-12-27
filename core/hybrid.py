"""Document metadata and normalization of dates and amounts."""

import re
from datetime import date
from decimal import Decimal
from .quality import MONTHS

DATE = (
    r"(?:\d{4}-\d\d-\d\d|\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{1,2}\s+(?:" + "|".join(MONTHS) + r")\s+\d{4})"
)
MONEY = r"(?<![\d.,])(?:\d{1,3}(?: \d{3})+|\d+)(?:[,.]\d{1,2})?\s*(?:руб(?:лей|ля|ль)?\.?|₽)(?:\s*\d{1,2}\s*коп(?:еек|ейки|ейка)?\.?)?"


def iso(value):
    text = re.sub(r"\s+г(?:ода?|.)?$", "", str(value).lower().strip())
    if not re.fullmatch(DATE, text):
        return ""
    a, b, c = re.split(r"[./-]|\s+", text)
    if len(a) == 4:
        a, c = c, a
    try:
        return date(int(c), MONTHS.index(b) + 1 if b in MONTHS else int(b), int(a)).isoformat()
    except ValueError:
        return ""


def compact(t):
    return " ".join(t.split())


def amount(x):
    nums = re.findall(r"\d+(?:[.,]\d+)?", x.replace(" ", ""))
    return Decimal(nums[0].replace(",", ".")) + (Decimal(nums[1]) / 100 if len(nums) > 1 else 0)


def extract_metadata(sources):
    cards = []
    for src in sources:
        doc = src.id.split("S")[0]
        loc = f"{src.filename}, {src.locator}"
        t = compact(src.text)
        if not cards or cards[-1]["doc"] != doc:
            cards.append(
                dict(doc=doc, file=src.filename, fields={}, money=[], rules=[], dates=[], mentions=[])
            )
        card = cards[-1]
        fields = card["fields"]
        if (
            card["rules"]
            and not card["rules"][-1]["text"].endswith(".")
            and src.locator.startswith("стр.")
        ):
            prev = card["rules"][-1]
            tail = re.sub(r"^\d+\s+", "", t).split(".")[0]
            if tail:
                prev["text"] += " " + tail + ("." if "." in t else "")
                prev["source"] += " + " + src.locator

        def find(label, pattern):
            m = re.search(pattern, t, re.I)
            if m:
                fields.setdefault(label, m[1].strip())

        find("Дело", r"дело\s*№?\s*([АA]\d{2}\s*[-–]\s*\d+/\d{4})")
        find("Суд", r"(Арбитражный суд [А-ЯЁа-яё -]{3,70}?)(?=\s+\d{6}|\s+в составе)")
        find("Судья", r"Судья\s+([А-ЯЁ]\.\s*[А-ЯЁ]\.\s*[А-ЯЁа-яё-]+)")
        org = r"(?:обществ[аоу] с ограниченной ответственностью|ООО)\s*«([^»]+)»"
        parties = re.search(
            r"по иск(?:овому заявлению|у)\s+" + org + r"[^«]{0,170}?\sк\s+" + org, t, re.I
        )
        if parties:
            fields.update({"Истец": "ООО «" + parties[1] + "»", "Ответчик": "ООО «" + parties[2] + "»"})
        for m in re.finditer(
            r"(?:Лица, участвующие в деле|Решение по делу, рассмотренному|Решение может быть обжаловано|Решение подлежит)[^.]{5,900}(?:\.|$)",
            t,
            re.I,
        ):
            card["rules"].append(dict(text=m[0], source=loc))
    return cards
