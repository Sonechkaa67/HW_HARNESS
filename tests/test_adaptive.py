"""Invariance, size limits and source windows on inputs outside the benchmark."""

from core.fragments import Dossier, split_text
from core.prompts import BRIEF, CALENDAR, COMBINED, EDITOR
from core.chronology import analyze
from core.documents import Source
from .test_chronology import Script, source, a, pages, story, empty, added
import pytest


def test_dates_not_cut():
    for n in range(290, 324):
        text = "я" * n + " 12 сентября 2024 года."
        parts = list(split_text(text))
        assert " ".join(parts) == text and any("12 сентября 2024" in t for t in parts)


def test_different_cases_and_names_no_semantic_route_change():
    for year in range(1990, 2031, 5):
        for day in (1, 14, 28):
            s = Source(
                "D1S1",
                "истец-ответчик.pdf",
                "стр. 1",
                f"Дело № А17-282/{year}. Уведомление от {day}.07.{year}.",
            )
            expected = f"{year}-07-{day:02}"
            c = Script(
                dict(brief=[dict(title="Обзор", refs=[1])]),
                dict(events=[dict(a, refs=[1], date=expected, time="document")]),
            )
            r = analyze([s], c)
            assert [prompt for prompt, _ in c.calls] == [BRIEF, CALENDAR, EDITOR]
            assert r["events"][0]["date"] == expected
            assert s.filename not in c.calls[0][1] and c.calls[0][1] == c.calls[1][1]


def test_document_grouping_preserves_same_day():
    s = source(1, "Письмо от 08.09.2028", doc=2)
    c = Script(story, dict(events=[a, dict(a, refs=[3])]))
    r = analyze([*pages, s], c)
    assert len(r["cards"]) == 2 and len(c.calls) == 3 and "Документ D2" in c.calls[0][1]
    assert len(r["events"]) == 2 and {e["source_id"] for e in r["events"]} == {
        "D1S1",
        "D2S1",
    }


def test_maximum_text_budget_no_loss():
    s = source(1, ("Данные поставки. " * 7000)[:100000])
    doc = Dossier([s])
    first, last = doc.parts()
    assert first | last == doc.keys and len(first & last) == 1
    assert " ".join(q for _, q in doc.index.values()) == s.text.strip()
    shared = dict(title="Общее", refs=[max(first)])
    c = Script(
        dict(events=[dict(title="Начало", refs=[1]), shared]),
        dict(events=[shared, dict(title="Конец", refs=[max(last)])]),
    )
    r = analyze([s], c)
    assert r["chunks"] == 2 and [p for p, u in c.calls] == [COMBINED, COMBINED, EDITOR]
    assert len(r["events"]) == 3 and len(r["events"][1]["draft_ids"]) == 2
    assert r["incomplete_chunks"] and r["audit"]["review"]["scope"] == "partial"
    assert len(c.calls[2][1]) <= 55000


def test_cross_window_reference_blocked():
    s = source(1, "Условия. " * 8100)
    c = Script(
        dict(events=[dict(title="Начало", refs=[1])]),
        dict(events=[dict(title="Конец", refs=[1])]),
        dict(events=[dict(title="Конец", refs=[1])]),
    )
    r = analyze([s], c)
    assert len(r["events"]) == 1 and r["incomplete_chunks"]
    assert c.calls[-1][1] == c.calls[1][1]


def test_editor_has_full_context_when_it_fits():
    s = source(1, "Условия. " * 3200 + " Событие 06.12.2018.")
    doc = Dossier([s])
    last = max(doc.keys)
    c = Script(
        dict(
            brief=[dict(title="Обзор", description="Событие 06.12.2018", refs=[last])]
        ),
        empty,
        dict(changes=[added(dict(title="Событие", date="2018-12-06", refs=[last]))]),
    )
    r = analyze([s], c)
    assert c.calls[-1][0] == EDITOR and c.calls[-1][1].startswith(c.calls[1][1])
    assert not r["incomplete_chunks"] and r["events"][0]["date"] == "2018-12-06"


def test_repair_cannot_cite_hidden_excerpt():
    s = source(1, "Протоколы. " * 8000 + " Документ 06.12.2018.")
    doc = Dossier([s])
    hidden = max(doc.keys) - 25
    c = Script(
        dict(brief=[dict(title="Обзор", refs=[1])]),
        dict(events=[dict(title="Поступление", refs=[max(doc.keys)])]),
        dict(
            changes=[
                added(
                    dict(
                        title="Событие",
                        date="2018-12-06",
                        refs=[hidden],
                        date_refs=[max(doc.keys)],
                    )
                )
            ]
        ),
    )
    r = analyze([s], c)
    assert f"[{hidden}] " not in c.calls[-1][1]
    assert r["incomplete_chunks"] and len(r["events"]) == 1
    assert len(r["audit"]["review"]["rejected"]) == 1


def test_too_large_rejected_before_billing():
    c = Script()
    with pytest.raises(ValueError):
        analyze([source(1, "x" * 100001)], c)
    assert not c.calls


def test_fenced_json():
    c = Script(
        story,
        '```json\n{"events":[{"title":"Факт","refs":[1],"date":"2028-09-08"}]}\n```',
    )
    assert analyze(pages, c)["events"][0]["date"] == "2028-09-08"


@pytest.mark.parametrize(
    "text",
    [
        "«01» февраля 2030 года",
        "« 01 » февраля 2030",
        "1. 02. 2030",
        "2030-02-01",
        "2030 - 02 - 01",
        "1/2/2030",
        "1.02.2030г.",
    ],
)
def test_full_dates_keep_original_text(text):
    s = source(1, "Письмо от " + text)
    r = analyze(
        [s],
        Script(
            dict(brief=[dict(title="Суть", refs=[1])]),
            dict(events=[dict(a, date=text)]),
        ),
    )
    assert not r["validation_warnings"]
    assert r["events"][0]["quote"] == s.text and r["events"][0]["date"] == "2030-02-01"


def test_no_calendar_inference_for_incomplete_dates():
    s = source(
        1,
        "Отчёт за 2021 год, письмо 31 февраля 2023 года, заявление 15.11. № 7-12/2032",
    )
    assert not Dossier([s]).locations


@pytest.mark.parametrize("count", [1, 3, 7, 12, 24, 41])
def test_arbitrary_inventory_size_across_dates(count):
    from datetime import date, timedelta
    import random

    ss = []
    rows = []
    for i in range(count):
        d = (date(2032, 2, 28) + timedelta(days=i // 2)).isoformat()
        name = f"Протокол измерения № {200+i}"
        ss.append(source(i + 1, name + " от " + d))
        rows.append(
            dict(title=name, date=d, refs=[i + 1], status="court", time="document")
        )
    random.Random(count).shuffle(rows)
    c = Script(
        dict(brief=[dict(title="Разногласия об измерениях", refs=[1])]),
        dict(events=rows),
    )
    result = analyze(ss, c)
    assert len(c.calls) == 3 and not result["validation_warnings"]
    assert len(result["events"]) == count
    assert {e["title"] for e in result["events"]} == {e["title"] for e in rows}
    assert [e["date"] for e in result["events"]] == sorted(e["date"] for e in rows)
