"""Passages for reading a decision alongside its chronology."""

import re
from .hybrid import compact


def display_date(day):
    return ".".join(reversed(day.split("-"))) if day else "Без даты"


def period_label(e):
    first = display_date(e["date"])
    return first + " — " + display_date(e["end_date"]) if e.get("end_date") else first


def order_passages(sources):
    orders = []
    active = None
    marker = (
        r"(?<!\w)(?:"
        + "|".join(
            r"\s*".join(word)
            for word in ("решил", "постановил", "определил", "постановила", "определила")
        )
        + r")\s*:"
    )
    stop = r"(?:^|\s+)(?:Лица, участвующие|На решение может|(?:Решение|Определение|Постановление) (?:по делу|может быть обжаловано|подлежит|вступает)|Судья\b|Председательствующий\b)"
    for src in sources:
        text = compact(src.text)
        key = src.id.split("S")[0]
        heading = re.search(marker, text, re.I)
        if heading:
            active = key
        if active == key:
            tail = text[heading.end() :].strip() if heading else re.sub(r"^\d{1,3}\s+", "", text)
            end = re.search(stop, tail, re.I)
            if end:
                tail = tail[: end.start()].strip()
                active = None
            if tail and not re.fullmatch(r"(?:[АA]\d{2}[-–]\d+/\d{4}\s*)?\d{1,3}", tail):
                orders.append((src, tail))
    return orders


def category(e):
    title = e["title"].lower()
    for name, pattern in [
        ("Расчёты", "пен[иея]|период|оплата|аванс|плат[её]ж"),
        ("Договор", "договор"),
        ("Исполнение", "поставк|отгруз|передач|недостат"),
        ("Переписка", "письмо|претензи"),
        ("Заседание", "заседан"),
        ("Решение", "решени|судебный акт"),
        ("Процесс", "отзыв|суд|исков|заявлен"),
    ]:
        if re.search(pattern, title):
            return name
    return "Прочее"
