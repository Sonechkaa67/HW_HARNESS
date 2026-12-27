"""Small, source-bound records shared by both readings. No legal inference."""

from dataclasses import dataclass
import json
import re
from .quality import STATUSES
from .fragments import calendar_day, days_in

STATUS = dict(zip(("claim", "defense", "court", "process", "other"), STATUSES))
TIME = {
    "action": "Дата действия",
    "document": "Дата документа",
    "as_of": "Состояние на дату",
    "period": "Период",
    "start": "Начало периода",
    "end": "Окончание периода",
    "deadline": "Срок",
}


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def bad_number(_):
    raise ValueError("Недопустимое число в JSON.")


def unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Повторный ключ в JSON.")
    return result


def _parse(text):
    return json.loads(text, parse_constant=bad_number, object_pairs_hook=unique_object)


def decode(text, *, editor=False, repairs=None):
    """Try one closing delimiter swap at the parser's exact error offset.

    Both parses are strict. Report a zero-based offset into the original reply
    only after the resulting envelope has also passed validation.
    """
    if not isinstance(text, str):
        raise ValueError("Ожидался текст JSON.")
    original = text
    text = re.sub(
        r"^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$", "", text.strip(), flags=re.I
    )
    repair = None
    try:
        try:
            data = _parse(text)
        except json.JSONDecodeError as error:
            pos = error.pos
            before = text[pos : pos + 1]
            after = {"]": "}", "}": "]"}.get(before)
            if after is None:
                raise
            data = _parse(text[:pos] + after + text[pos + 1 :])
            repair = dict(
                position=original.index(text) + pos, before=before, after=after
            )
        normalized = compact(data).encode("utf-8").decode("utf-8")
        if re.search(r"\\u(?:000[0-8bef]|001[0-9a-f])|[\ufffe\uffff]", normalized):
            raise ValueError("Недопустимый символ в ответе.")
    except (ValueError, RecursionError) as error:
        raise ValueError("Не удалось прочитать JSON модели.") from error
    if editor:
        if (
            not isinstance(data, dict)
            or set(data) != {"changes"}
            or not isinstance(data["changes"], list)
        ):
            raise ValueError("Ожидался только список правок в поле changes.")
    else:
        if isinstance(data, list):
            data = {"events": data}
        groups = ("events", "brief", "periods")
        if not isinstance(data, dict) or not any(k in data for k in groups):
            raise ValueError("В ответе нет записей.")
        if any(not isinstance(data.get(k, []), list) for k in groups):
            raise ValueError("Неверная структура списка записей.")
    if repair is not None and repairs is not None:
        repairs.append(repair)
    return data


def string(value):
    return value.strip() if isinstance(value, str) else ""


def refs(values, visible, errors):
    if not isinstance(values, list):
        values = [values]
    result = []
    for value in values:
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,7}", value):
            value = int(value)
        if type(value) is not int or value not in visible:
            errors.append("Ссылка вне показанных фрагментов")
        elif value not in result:
            result.append(value)
    return result


@dataclass
class Entry:
    key: str
    group: str
    raw: dict
    event: dict
    errors: list
    requested: set
    facts: set
    expect_date: bool

    @property
    def valid(self):
        return bool(self.facts and self.event["title"])

    @property
    def span(self):
        return {self.event[k] for k in ("date", "end_date") if self.event[k]}

    def cues(self):
        """A day in prose is a question for the model, never a new calendar entry."""
        mentioned = days_in(self.event["title"] + " " + self.event["description"])
        return mentioned & {
            day for ref in self.event["supports"] for day in days_in(ref["quote"])
        }


def entry(doc, visible, key, group, row, require_date):
    errors = []
    if not isinstance(row, dict):
        errors.append("Неверная запись")
        row = {}

    def field(name):
        value = row.get(name)
        if value is not None and not isinstance(value, str):
            errors.append("Неверный формат поля " + name)
        return string(value)

    title = field("title")
    if not title:
        errors.append("Нет названия")
    fact = refs(row.get("refs", []), visible, errors)
    if not fact:
        errors.append("Нет источника события")
    docs = {doc.documents[k] for k in fact}
    links = []
    for k in refs(row.get("date_refs", []), visible, errors):
        if doc.documents[k] not in docs:
            errors.append("Дата из другого документа без связи с фактом")
        elif k not in fact:
            links.append(k)
    role = field("time")
    original = field("date")
    last = field("end_date")
    start = calendar_day(original)
    end = calendar_day(last)
    requested = {start, end} - {""}
    is_period = bool(
        group == "periods"
        or last
        or role == "period"
        or row.get("end_date") not in (None, "")
    )
    proof = set(fact + links)
    if is_period and (not start or not end or end < start):
        errors.append("Неверные границы периода")
        start = end = ""
    elif not start and (original or require_date or row.get("date") not in (None, "")):
        errors.append("Дата не указана или повреждена")
    elif any(not (doc.locations.get(day, set()) & proof) for day in requested):
        errors.append("Даты нет в подтверждениях события")
        start = end = ""
    if not start:
        end = role = ""
    elif end:
        role = "period"
    elif role not in TIME:
        role = ""
    supports = []
    for k in fact + links:
        s, q = doc.index[k]
        confirms = any(k in doc.locations.get(d, ()) for d in (start, end) if d)
        if k not in fact and not confirms:
            continue
        supports.append(
            dict(
                fragment=k,
                source_id=s.id,
                source=s.filename + ", " + s.locator,
                quote=q,
                role=("fact_time" if k in fact else "time") if confirms else "fact",
            )
        )
    main = supports[0] if supports else {}
    status = field("status")
    status = STATUS.get(status, status)
    label = field("document")
    event = dict(
        title=title,
        description=field("description") or title,
        participant=field("participant"),
        status=status if status in STATUSES and fact else "Не определено",
        date=start,
        end_date=end,
        date_original=original,
        date_verified=bool(start),
        temporal_type=role,
        temporal_text=TIME.get(role, ""),
        source_id=main.get("source_id", ""),
        source=main.get("source", ""),
        quote=main.get("quote", ""),
        quote_verified=bool(fact),
        supports=supports,
        origin="Модель",
        reviewed=False,
        evidence=[label] if label and fact else [],
        draft_ids=[key],
        record_id=key,
        issue=", ".join(dict.fromkeys(errors)),
    )
    return Entry(
        key,
        group,
        row,
        event,
        list(dict.fromkeys(errors)),
        requested,
        set(fact),
        require_date,
    )


def read_batch(data, doc, visible, prefix, role):
    groups = (
        ("brief", "events", "periods")
        if role in ("brief", "combined")
        else ("events", "periods")
    )
    if not any(k in data for k in groups):
        raise ValueError("Нет ожидаемой части ответа.")
    records = []
    for group in groups:
        for i, row in enumerate(data.get(group, []), 1):
            key = prefix + {"brief": "S", "events": "E", "periods": "P"}[group] + str(i)
            records.append(entry(doc, visible, key, group, row, role == "calendar"))
    if role == "brief" and not any(
        r.valid and (r.group == "brief" or not r.span) for r in records
    ):
        raise ValueError("Не получен разбор обстоятельств дела.")
    if records and not any(r.valid for r in records):
        raise ValueError("У записей нет проверяемых источников.")
    return records


def render(records):
    # Collapse identical output (including content, roles and source addresses).
    # Sharing a day, a document, an amount or a title is insufficient.
    seen = {}
    brief = []
    timeline = []
    for r in records:
        if not r.valid:
            continue
        event = dict(r.event, draft_ids=list(r.event["draft_ids"]))
        is_brief = r.group == "brief"
        signature = (
            is_brief,
            compact(
                {
                    k: v
                    for k, v in event.items()
                    if k not in {"record_id", "draft_ids", "date_original"}
                }
            ),
        )
        if signature in seen:
            seen[signature]["draft_ids"].extend(event["draft_ids"])
        else:
            seen[signature] = event
            (brief if is_brief else timeline).append(event)

    # The story and register can return precisely the same payload with only
    # timing added. Share that one entry if there is exactly one dated copy.
    # Neither similar wording nor the date alone ever identifies an event.
    def payload(e):
        return (
            e["title"],
            e["description"],
            e["participant"],
            e["status"],
            tuple(e["evidence"]),
            tuple(ref["fragment"] for ref in e["supports"]),
        )

    dated = {}
    for e in timeline:
        if e["date"] and not e["issue"]:
            dated.setdefault(payload(e), []).append(e)
    visible = []
    for e in timeline:
        copies = dated.get(payload(e), [])
        if not e["date"] and not e["issue"] and len(copies) == 1:
            copies[0]["draft_ids"].extend(e["draft_ids"])
        else:
            visible.append(e)
    timeline = visible
    timeline.sort(key=lambda e: (not e["date"], e["date"]))
    for prefix, group in (("S", brief), ("E", timeline)):
        for i, e in enumerate(group, 1):
            e["id"] = f"{prefix}{i:03}"
    return brief, timeline
