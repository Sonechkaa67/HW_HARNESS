"""Two independent readings, followed by one editorial review or recovery."""

from time import monotonic
from .documents import MAX_TOTAL_CHARS
from .fragments import Dossier
from . import prompts
from .ledger import decode, read_batch, render, string
from .editor import plan_review, apply_review
from .providers import ProviderError, OutputLimit
from .hybrid import extract_metadata
from .reading import order_passages

REVISION = "8.2"
MAX_CALLS = 3


def reading_view(sources, timeline):
    cards = extract_metadata(sources)
    positions = []
    for e in timeline:
        role = {"Утверждение истца": "Истец", "Утверждение ответчика": "Ответчик"}.get(
            e["status"]
        )
        if role and e["supports"]:
            positions.append(
                dict(
                    role=role,
                    text=e["description"],
                    quote=e["quote"],
                    source_id=e["source_id"],
                    source=e["source"],
                )
            )
    for c in cards:
        pages = [s for s in sources if s.id.split("S")[0] == c["doc"]]
        orders = order_passages(pages)
        c["order_parts"] = [{"source_id": s.id, "quote": q} for s, q in orders]
        c["order"] = " ".join(q for s, q in orders)
        c["order_page"] = ", ".join(dict.fromkeys(s.locator for s, q in orders))
        c.setdefault("claims", [])
    title = next(
        (c["fields"]["Дело"] for c in cards if c["fields"].get("Дело")),
        sources[0].filename,
    )
    return cards, positions, title


class Session:
    def __init__(self, client, progress):
        self.client = client
        self.progress = progress
        self.raw = []
        self.steps = []

    def read(self, doc, role, prefix, visible, prompt, label, extra=""):
        if len(self.steps) >= MAX_CALLS:
            raise RuntimeError("Исчерпан бюджет анализа.")
        text = doc.text(visible) + extra
        self.progress(label)
        stage = dict(
            label=label,
            role=role,
            fragments=len(visible),
            input_chars=len(text) + len(prompt),
        )
        self.steps.append(stage)
        tick = monotonic()
        try:
            answer = self.client.complete(prompt, text)
            stage.update(raw_index=len(self.raw), output_chars=len(answer))
            self.raw.append(answer)
            repairs = []
            data = decode(answer, editor=role == "editor", repairs=repairs)
            if repairs:
                stage["repairs"] = repairs
            if role == "editor":
                stage["proposed"] = len(data["changes"])
                return data["changes"]
            records = read_batch(data, doc, visible, prefix, role)
            stage.update(
                records=len(records),
                dated=sum(bool(r.span) and r.valid for r in records),
                periods=sum(bool(r.event["end_date"]) and r.valid for r in records),
            )
            return records, string(data.get("no_dates"))
        except (ValueError, ProviderError) as exc:
            stage.update(failed=True, error=str(exc))
            if hasattr(self.client, "discard"):
                self.client.discard(prompt, text)
            raise
        finally:
            stage["seconds"] = round(monotonic() - tick, 3)


def dates(records):
    return {d for r in records if r.group != "brief" and r.valid for d in r.span}


def analyze(sources, client, progress=lambda _: None):
    if not sources or sum(len(s.text) for s in sources) > MAX_TOTAL_CHARS:
        raise ValueError("Нужны читаемые материалы до 100 000 символов.")
    tick = monotonic()
    doc = Dossier(sources)
    parts = doc.parts()
    session = Session(client, progress)
    if len(parts) == 1:
        jobs = [
            ("brief", "A", doc.keys, prompts.BRIEF, "Восстанавливаем историю спора"),
            ("calendar", "B", doc.keys, prompts.CALENDAR, "Собираем события и периоды"),
        ]
    else:
        jobs = [
            (
                "combined",
                "AB"[i],
                visible,
                prompts.COMBINED,
                f"Изучаем материалы · часть {i+1} из {len(parts)}",
            )
            for i, visible in enumerate(parts)
        ]
    batches = {}
    failed = {}
    interrupt = ""
    reasons = []
    review = dict(status="skipped", scope="partial", applied=[], rejected=[])
    errors = []
    for i, (role, prefix, visible, prompt, label) in enumerate(jobs):
        try:
            batches[i] = session.read(doc, role, prefix, visible, prompt, label)
        except (ValueError, OutputLimit) as exc:
            failed[i] = str(exc)
        except ProviderError as exc:
            if not any(r.valid for rows, _ in batches.values() for r in rows):
                raise
            interrupt = str(exc)
            break

    def current():
        return [r for i in sorted(batches) for r in batches[i][0]]

    records = current()
    initial = sorted(dates(records))
    drafts = {r.key: r.raw for r in records}
    if not interrupt and failed:
        # Retry the damaged role instead of editing incomplete drafts.
        # A recoverable delimiter error has already been resolved locally.
        i = max(failed)
        role, prefix, visible, prompt, _ = jobs[i]
        reasons.append("invalid_" + role)
        try:
            batches[i] = session.read(
                doc,
                role,
                prefix,
                visible,
                prompt + prompts.RETRY,
                "Восстанавливаем повреждённый ответ",
            )
            del failed[i]
            records = current()
            drafts.update({r.key: r.raw for r in batches[i][0]})
        except (ValueError, OutputLimit) as exc:
            failed[i] = str(exc)
        except ProviderError as exc:
            interrupt = str(exc)
    if not interrupt and not failed and len(session.steps) < MAX_CALLS:
        reasons.append("editorial_review")
        before_brief, before_events = render(records)
        review["before"] = dict(brief=before_brief, events=before_events)
        try:
            plan = plan_review(doc, records)
            review.update(
                scope=plan.scope,
                visible=sorted(plan.visible),
                targets=list(plan.targets),
            )
            proposals = session.read(
                doc,
                "editor",
                "C",
                plan.visible,
                prompts.EDITOR,
                "Сверяем выводы и хронологию с материалами",
                plan.extra,
            )
            records, accepted, rejected, edits = apply_review(
                doc, plan, records, proposals
            )
            drafts.update(edits)
            state = "applied" if accepted else "unchanged"
            if rejected or plan.scope == "partial":
                state = "partial"
                errors.append(dict(reason="Итоговая сверка выполнена частично."))
            review.update(status=state, applied=accepted, rejected=rejected)
            session.steps[-1].update(applied=len(accepted), rejected=len(rejected))
        except (ValueError, ProviderError) as exc:
            review.update(status="failed", error=str(exc))
            errors.append(dict(reason=str(exc), role="editor"))
            if isinstance(exc, ProviderError) and not isinstance(exc, OutputLimit):
                interrupt = str(exc)
    else:
        errors.append(dict(reason="Итоговая сверка не выполнена.", role="editor"))
    brief, timeline = render(records)
    if not timeline and not brief:
        if interrupt:
            raise ProviderError(interrupt)
        raise ValueError(
            "Не удалось связать выводы с текстом документа. Проверьте читаемость файла и повторите анализ."
        )
    if interrupt and review["status"] != "failed":
        errors.append(dict(reason=interrupt))
    for i, error in failed.items():
        errors.append(
            dict(reason=error, role=jobs[i][0], part=i + 1 if len(parts) > 1 else 1)
        )
    for r in records:
        if r.errors:
            errors.append(dict(id=r.key, reason=r.event["issue"]))
    used = dates(records)
    cues = {d for r in records if r.valid and r.group == "brief" for d in r.cues()}
    unresolved = sorted(cues - used)
    if unresolved:
        errors.append(
            dict(reason="Упомянутые в обзоре даты не попали на шкалу", dates=unresolved)
        )
    no_dates = batches.get(1, ([], ""))[1] if len(parts) == 1 else ""
    if used:
        no_dates = ""
    if not used and doc.locations and not no_dates:
        errors.append(dict(reason="Нет подтверждённых датированных событий"))
    if not brief:
        errors.append(dict(reason="Нет краткого изложения дела."))
    if not timeline and not no_dates:
        errors.append(dict(reason="Не получены отдельные события"))
    cards, positions, title = reading_view(sources, brief + timeline)
    return dict(
        format_version=5,
        title=title,
        events=timeline,
        brief=brief,
        cards=cards,
        positions=positions,
        rejected=sum(not r.valid for r in records),
        revision=REVISION,
        route="independent" if len(parts) == 1 else "two_parts",
        interrupted=interrupt,
        stage_metrics=session.steps,
        drafts=drafts,
        unverified_records={r.key: r.raw for r in records if not r.valid},
        audit=dict(
            calendar=sorted(doc.locations),
            initial_dates=initial,
            review=review,
            unresolved=unresolved,
            no_dates=no_dates,
            checked=not errors,
            pending=sorted(doc.locations.keys() - used),
            call_limit=MAX_CALLS,
        ),
        review_reasons=reasons,
        fragments={
            str(k): dict(source_id=s.id, quote=q) for k, (s, q) in doc.index.items()
        },
        chunks=len(parts),
        raw_answers=session.raw,
        steps=[s["label"] for s in session.steps],
        incomplete_chunks=list(range(1, len(parts) + 1)) if errors else [],
        requested_model=getattr(client, "model", ""),
        models=sorted(getattr(client, "actual_models", [])),
        provider="GigaChat",
        usage=dict(getattr(client, "usage", {})),
        elapsed_seconds=round(monotonic() - tick, 3),
        validation_warnings=errors,
    )
