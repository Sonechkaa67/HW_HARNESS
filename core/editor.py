"""One review of the original and the drafts. No document-specific rules."""

import re
from collections import Counter
from dataclasses import dataclass

from .fragments import PART_SIZE, days_in
from .hybrid import MONEY, amount
from .ledger import STATUS, TIME, compact, entry, refs, string


@dataclass
class ReviewPlan:
    visible: set
    targets: dict
    extra: str
    scope: str


def _draft(r):
    # Expose rejected date candidates, not just what reached the chart.
    row = {"group": r.group}
    for key in (
        "title",
        "description",
        "status",
        "participant",
        "document",
        "date",
        "end_date",
        "time",
        "refs",
        "date_refs",
    ):
        if r.raw.get(key) and (
            key != "description" or r.raw[key] != r.raw.get("title")
        ):
            row[key] = r.raw[key]
    if r.errors:
        row["issues"] = r.errors
    return row


def _window(doc, records, budget):
    """For long files prioritise both ends of each document and evidence.
    Only whole source fragments are shown. Selection never assigns a date.
    """
    ends = set(doc.boundaries)
    for k in doc.boundaries:
        for i in range(k - 3, k + 4):
            if doc.documents.get(i) == doc.documents[k]:
                ends.add(i)
    anchors = {s["fragment"] for r in records for s in r.event["supports"]}
    dates = {d for r in records if r.errors for d in r.requested}
    dates.update(day for r in records if r.group == "brief" for day in r.cues())
    candidates = {i for d in dates for i in doc.locations.get(d, set())}
    neighbors = {
        j
        for i in anchors | candidates
        for j in (i - 1, i + 1)
        if doc.documents.get(j) == doc.documents[i]
    }
    facts = {i for r in records if r.group == "brief" or r.errors for i in r.facts}
    picked = set()
    for group in (
        doc.boundaries,
        ends,
        facts,
        candidates,
        anchors,
        neighbors,
        doc.keys,
    ):
        for i in sorted(group - picked):
            cost = doc.costs[i] + len(doc.documents[i]) + 17
            if cost <= budget:
                picked.add(i)
                budget -= cost
    return picked


def plan_review(doc, records):
    """Fit the same input envelope as a reading, with space for primary sources."""
    prefix = "\n\nКонец материалов. Черновики для проверки\n"
    targets = {}
    rows = {}
    remaining = PART_SIZE // 2
    # Prefer the brief and disputed entries if unusually large drafts do not fit.
    for r in sorted(records, key=lambda x: (x.group != "brief", not x.errors)):
        row = _draft(r)
        size = len(compact({r.key: row}))
        if size <= remaining:
            targets[r.key] = r
            rows[r.key] = row
            remaining -= size
    # These are candidates, never a quota or a source of new dates.
    on_chart = {d for r in records if r.valid and r.group != "brief" for d in r.span}
    in_text = {d for r in records if r.valid and r.group == "brief" for d in r.cues()}
    body = {
        "drafts": rows,
        "partial": False,
        "brief_dates_outside_chart": sorted(in_text - on_chart),
    }
    extra = prefix + compact(body)
    visible = doc.keys
    if len(doc.text(visible)) + len(extra) > PART_SIZE:
        visible = _window(doc, list(targets.values()), PART_SIZE - len(extra))
    partial = len(targets) != len(records) or visible != doc.keys
    if partial:
        body["partial"] = True
        extra = prefix + compact(body)
    if not visible or not targets:
        raise ValueError("Недостаточно места для проверки материалов.")
    return ReviewPlan(visible, targets, extra, "partial" if partial else "full")


def _documents(doc, ids):
    return {doc.documents[i] for i in ids}


def _rubles(text):
    """Compare explicit ruble literals only, never infer what they represent."""
    return {amount(m[0]) for m in re.finditer(MONEY, " ".join(text.split()), re.I)}


def _verify_text(doc, item):
    support = {s["fragment"] for s in item.event["supports"]}
    text = item.event["title"] + " " + item.event["description"]
    if any(not doc.locations.get(day, set()) & support for day in days_in(text)):
        raise ValueError("Дата из текста правки отсутствует в источниках.")
    # Adjacent excerpts may divide a monetary expression. Do not join distant
    # numbers or concatenate amounts across documents.
    amounts = _rubles(text)
    if not amounts:
        return
    groups = []
    previous = None
    for i in sorted(support):
        q = doc.index[i][1]
        if (
            previous is not None
            and previous + 1 == i
            and doc.documents[previous] == doc.documents[i]
        ):
            groups[-1] += " " + q
        else:
            groups.append(q)
        previous = i
    available = {value for text in groups for value in _rubles(text)}
    if amounts - available:
        raise ValueError("Сумма из текста правки отсутствует в источниках.")


def _include(doc, plan, target, row, group, key, op):
    """Validate a proposed entry from scratch; never copy model-supplied quotes."""
    if op == "cite":
        if set(row) - {"refs", "date_refs"} or not row:
            raise ValueError("При смене источника изменён текст.")
        row = {**target.raw, "date_refs": [], **row}
    else:
        if not (
            string(row.get("title"))
            and string(row.get("description"))
            and string(row.get("status")) in STATUS
        ):
            raise ValueError("Неполная правка записи.")
        if "time" in row and string(row["time"]) not in TIME:
            raise ValueError("Неизвестная роль даты.")
    if group == "brief" and (row.get("date") or row.get("end_date")):
        raise ValueError("Для датированного события нужен календарь.")
    item = entry(doc, plan.visible, key, group, row, False)
    if item.errors or not item.valid:
        raise ValueError(item.event["issue"] or "Нет подтверждения правки.")
    if group == "periods" and not item.event["end_date"]:
        raise ValueError("У периода нет обеих границ.")
    if target:
        previous = _documents(doc, target.facts)
        current = _documents(doc, item.facts)
        if previous and (
            not previous & current or (group != "brief" and not current <= previous)
        ):
            raise ValueError("Источник подменён другим документом.")
        if target.span and not item.span:
            raise ValueError("Замена теряет дату.")
        if target.span and not (target.facts & item.facts or target.span & item.span):
            raise ValueError("Не сохранилась связь с датированным действием.")
        if target.event["end_date"] and not item.event["end_date"]:
            raise ValueError("Замена теряет период.")
        if op == "cite" and target.requested and not item.span:
            raise ValueError("Дата не восстановлена.")
        item.event["draft_ids"] = [target.key, item.key]
    _verify_text(doc, item)
    return item


TEXT_FIELDS = {
    "title",
    "description",
    "status",
    "refs",
    "date_refs",
    "time",
    "date",
    "end_date",
    "participant",
    "document",
}
META_FIELDS = {"op", "reason", "target", "group", "keep"}


def _check(doc, plan, patch, key, targeted):
    if not isinstance(patch, dict) or set(patch) - TEXT_FIELDS - META_FIELDS:
        raise ValueError("Неизвестная структура правки.")
    op = string(patch.get("op"))
    if op not in ("add", "replace", "cite", "duplicate", "remove"):
        raise ValueError("Неизвестная операция.")
    if not string(patch.get("reason")):
        raise ValueError("Нет объяснения правки.")
    if "keep" in patch and op != "duplicate":
        raise ValueError("Лишняя ссылка на запись.")
    target = plan.targets.get(string(patch.get("target")))
    if op == "add":
        if patch.get("target") not in (None, ""):
            raise ValueError("Добавление не может подменять запись.")
    elif target is None or targeted[target.key] != 1:
        raise ValueError("Цель правки неизвестна или изменяется несколько раз.")
    elif not target.facts <= plan.visible:
        raise ValueError("Не все исходные ссылки видны редактору.")
    group = string(patch.get("group", target.group if target else ""))
    if group not in ("brief", "events", "periods") or target and target.group != group:
        raise ValueError("Неверный раздел правки.")
    row = {k: v for k, v in patch.items() if k in TEXT_FIELDS}
    if op == "duplicate":
        keep = plan.targets.get(string(patch.get("keep")))
        if (
            row
            or not keep
            or not keep.valid
            or keep.errors
            or targeted[keep.key]
            or keep.group != group
            or not keep.facts <= plan.visible
            or not target.facts & keep.facts
            or any(
                target.event[field] and target.event[field] != keep.event[field]
                for field in ("participant", "temporal_type")
            )
            or (
                target.event["status"] in (STATUS["claim"], STATUS["defense"])
                and target.event["status"] != keep.event["status"]
            )
            or (
                target.event["status"] == STATUS["court"]
                and keep.event["status"] != STATUS["court"]
            )
            or (target.span and target.span != keep.span)
            or (
                target.event["evidence"]
                and target.event["evidence"] != keep.event["evidence"]
            )
        ):
            raise ValueError("Не подтверждён повтор одной записи.")
        return None
    if op == "remove":
        errors = []
        proof = set(refs(row.get("refs"), plan.visible, errors))
        if (
            plan.scope != "full"
            or set(row) != {"refs"}
            or errors
            or not proof & target.facts
        ):
            raise ValueError(
                "Для исключения нужны исходные подтверждения и полный текст."
            )
        return None
    return _include(doc, plan, target, row, group, key, op)


def _identity(item):
    return (
        item.group,
        item.event["title"],
        item.event["description"],
        item.event["participant"],
        item.event["status"],
        tuple(item.event["evidence"]),
        item.event["date"],
        item.event["end_date"],
        tuple(sorted(item.facts)),
    )


def apply_review(doc, plan, records, changes):
    """Resolve against one immutable snapshot. No chained or last-write-wins edits."""
    targeted = Counter(string(p.get("target")) for p in changes if isinstance(p, dict))
    applied, rejected, replaced, added = [], [], {}, []
    drafts = {}
    identities = {_identity(r) for r in records if r.valid}
    for i, patch in enumerate(changes, 1):
        key = f"C{i}"
        info = {
            k: string(patch.get(k)) if isinstance(patch, dict) else ""
            for k in ("op", "target", "reason", "keep")
        }
        info["id"] = key
        try:
            item = _check(doc, plan, patch, key, targeted)
            if item is not None:
                prior = plan.targets.get(info["target"])
                identity = _identity(item)
                if identity in identities and (
                    not prior or identity != _identity(prior)
                ):
                    raise ValueError("Правка повторяет другую запись.")
                identities.add(identity)
        except ValueError as exc:
            rejected.append(dict(info, error=str(exc)))
            continue
        if item is not None:
            drafts[key] = item.raw
        if info["target"]:
            replaced[info["target"]] = item
        else:
            added.append(item)
        applied.append(info)
    # No proposal may erase the last usable item of an existing section.
    for is_brief in (True, False):
        group = [r for r in records if (r.group == "brief") == is_brief and r.valid]
        if group and all(replaced.get(r.key, r) is None for r in group):
            for r in group:
                del replaced[r.key]
                op = next(x for x in applied if x["target"] == r.key)
                applied.remove(op)
                rejected.append(dict(op, error="Удаляется весь раздел."))
    final = [replaced.get(r.key, r) for r in records]
    return [r for r in final if r is not None] + added, applied, rejected, drafts
