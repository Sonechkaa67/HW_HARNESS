"""Public contract exercised entirely on invented materials."""

import json
import pytest
from core.chronology import analyze, MAX_CALLS
from core.providers import Busy, OutputLimit
from core.documents import Source
from core.prompts import BRIEF, CALENDAR, EDITOR, BRIEF_RETRY, CALENDAR_RETRY
from core.exports import sections, docx_report, pdf_report


def source(n, text, doc=1):
    return Source(f"D{doc}S{n}", f"текст-{doc}.pdf", f"стр. {n}", text)


pages = [
    source(1, "Запрос направлен 8 сентября 2028 года."),
    source(2, "Кооператив получил его 10.09.2028. Ответ пока не поступил."),
]
a = dict(
    title="Направление запроса",
    date="2028-09-08",
    time="action",
    refs=[1],
    status="claim",
    participant="Союз",
)
b = dict(
    title="Получение запроса",
    date="2028-09-10",
    time="action",
    refs=[2],
    status="court",
)
story = dict(
    brief=[dict(title="Предмет разногласий", description="Задержка ответа", refs=[2])],
    events=[],
)
register = dict(events=[b, a], periods=[])
empty = dict(events=[], periods=[])
unchanged = {"changes": []}


def added(row):
    return dict(
        row,
        op="add",
        group="events",
        description=row["title"],
        reason="Отдельное действие в источнике",
        status=row.get("status", "court"),
    )


class Script:
    model = "test"

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.calls = []
        self.discarded = []

    def complete(self, prompt, text):
        self.calls.append((prompt, text))
        assert len(self.calls) <= MAX_CALLS
        data = next(self.answers, unchanged) if prompt == EDITOR else next(self.answers)
        if isinstance(data, BaseException):
            raise data
        return data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)

    def discard(self, *args):
        self.discarded.append(args)


def test_separate_readings_provenance_exports():
    c = Script(story, register)
    r = analyze(pages, c)
    assert [s for s, _ in c.calls] == [BRIEF, CALENDAR, EDITOR]
    assert c.calls[0][1] == c.calls[1][1]
    assert story["brief"][0]["title"] not in c.calls[1][1] and "{T" not in c.calls[0][1]
    assert not r["incomplete_chunks"] and r["audit"]["checked"]
    assert [s["role"] for s in r["stage_metrics"]] == ["brief", "calendar", "editor"]
    assert [e["date"] for e in r["events"]] == ["2028-09-08", "2028-09-10"]
    assert r["positions"][0]["quote"] == pages[0].text
    assert r["positions"][0]["text"] == a["title"]
    assert r["brief"][0]["source_id"] == "D1S2"
    assert ("quote", a["title"]) not in list(sections(r))
    assert docx_report(r).startswith(b"PK") and pdf_report(r).startswith(b"%PDF")


def test_no_auto_merge_for_one_day_multiple_actions():
    c = Script(
        story,
        dict(events=[a, dict(a, title="Направление уведомления", status="defense"), a]),
    )
    r = analyze(pages, c)
    assert len(r["events"]) == 2 and len(r["positions"]) == 2
    assert r["events"][0]["draft_ids"] == ["BE1", "BE3"]


def test_one_document_per_operation_same_day_even_same_title():
    ss = [source(1, "Первый модуль и второй модуль отправлены 02.03.2031.")]
    rows = [
        dict(title="Отправка", date="02.03.2031", document=x, refs=[1])
        for x in ["Первый", "Второй"]
    ]
    result = analyze(
        ss, Script(dict(brief=[dict(title="Обзор", refs=[1])]), dict(events=rows))
    )
    assert [e["evidence"] for e in result["events"]] == [["Первый"], ["Второй"]]


def test_undated_and_contested_kept():
    left = dict(story, events=[dict(title="Возражение", refs=[2], status="defense")])
    r = analyze(pages, Script(left, register))
    assert [x["id"] for x in r["events"]] == ["E001", "E002", "E003"]
    assert not r["events"][-1]["date"] and r["positions"][-1]["role"] == "Ответчик"


def test_second_occurrence_and_unrelated_date_no_extra_call():
    ss = pages + [source(3, "Распоряжение от 28.09.2026 утратило силу.")]
    c = Script(story, register)
    r = analyze(ss, c)
    assert len(c.calls) == 3
    assert r["audit"]["pending"] == ["2026-09-28"] and not r["incomplete_chunks"]


def test_no_dates_keeps_statements():
    left = dict(
        brief=[dict(title="Спор", refs=[1])],
        events=[dict(title="Возражение", refs=[1], status="defense")],
    )
    c = Script(left, empty)
    r = analyze([source(1, "Работу оспаривают.")], c)
    assert (
        len(c.calls) == 3 and not r["events"][0]["date"] and not r["incomplete_chunks"]
    )


def test_no_calendar_when_only_service_dates():
    c = Script(story, dict(empty, no_dates="Только упоминание редакции правил"))
    r = analyze(
        [source(1, "Правила от 12.01.2012"), source(2, "Содержание обращения")], c
    )
    assert (
        len(c.calls) == 3 and r["brief"] and not r["events"] and r["audit"]["checked"]
    )


@pytest.mark.parametrize("bad", [0, True, 888, {}, ["1"], None])
def test_bad_proof_never_authorizes_entire_case(bad):
    c = Script(story, dict(events=[a, dict(b, refs=[bad])]), unchanged)
    r = analyze(pages, c)
    assert [e["title"] for e in r["events"]] == [a["title"]]
    assert "BE2" in r["unverified_records"] and r["incomplete_chunks"]


def test_empty_register_gets_one_editor_request():
    c = Script(story, empty, dict(changes=[added(a), added(b)]))
    r = analyze(pages, c)
    assert [s for s, _ in c.calls] == [BRIEF, CALENDAR, EDITOR]
    assert r["review_reasons"] == ["editorial_review"]
    assert len(r["events"]) == 2 and not r["incomplete_chunks"]


def test_editor_cannot_replace_unrelated_or_unknown_entries():
    left = dict(
        brief=[dict(title="Обзор", refs=[2], description="Получено 10.09.2028")]
    )
    c = Script(
        left,
        dict(events=[a]),
        dict(
            changes=[
                dict(added(b), op="replace", target="BE1", refs=[1]),
                dict(added(a), op="replace", target="X"),
                added(b),
            ]
        ),
    )
    r = analyze(pages, c)
    assert len(r["events"]) == 2 and r["events"][0]["title"] == a["title"]
    assert len(r["audit"]["review"]["rejected"]) == 2
    assert r["incomplete_chunks"]


def test_no_grounding_day_found_elsewhere():
    c = Script(story, dict(events=[dict(a, date=b["date"])]), unchanged)
    r = analyze(pages, c)
    assert not r["events"][0]["date"] and r["incomplete_chunks"]
    assert r["events"][0]["source_id"] == "D1S1"


def test_other_document_does_not_supply_day():
    c = Script(story, dict(events=[dict(a, date=b["date"], date_refs=[2])]), unchanged)
    r = analyze([pages[0], source(1, pages[1].text, 2)], c)
    assert not r["events"][0]["date"]
    assert len(r["events"][0]["supports"]) == 1 and r["incomplete_chunks"]


def test_date_and_fact_split_across_pages():
    ss = [
        source(1, "Заключение от 23.12.2031"),
        source(2, "Измерения соответствуют норме."),
    ]
    c = Script(
        story,
        dict(
            events=[
                dict(title="Заключение", date="2031-12-23", refs=[2], date_refs=[1])
            ]
        ),
    )
    r = analyze(ss, c)
    e = r["events"][0]
    assert e["date"] == "2031-12-23" and e["source_id"] == "D1S2"
    assert [q["role"] for q in e["supports"]] == ["fact", "time"]
    assert not r["validation_warnings"] and len(c.calls) == 3


@pytest.mark.parametrize("include_refs", [True, False])
def test_restore_specific_record_only(include_refs):
    ss = [source(1, "Протокол от 20.05.2031."), source(2, "Осмотр завершён.")]
    row = dict(title="Протокол", date="2031-05-20", refs=[2])
    fix = dict(
        op="cite", target="BE1", date_refs=[1], reason="Дата на предыдущей странице"
    )
    if include_refs:
        fix.update(refs=[2])
    c = Script(story, dict(events=[row]), dict(changes=[fix]))
    r = analyze(ss, c)
    assert len(c.calls) == 3 and len(r["events"]) == 1 and not r["incomplete_chunks"]
    assert r["events"][0]["draft_ids"] == ["BE1", "C1"]
    assert r["events"][0]["date"] == row["date"]
    assert r["audit"]["review"]["applied"][0]["target"] == "BE1"


def test_cross_page_period_and_role():
    span = dict(
        title="Наблюдение", refs=[1], date_refs=[2], date=a["date"], end_date=b["date"]
    )
    r = analyze(pages, Script(story, dict(events=[], periods=[span])))
    e = r["events"][0]
    assert (e["end_date"], e["temporal_type"]) == ("2028-09-10", "period")
    assert r["stage_metrics"][1]["periods"] == 1 and not r["incomplete_chunks"]


@pytest.mark.parametrize(
    "bounds",
    [
        {},
        {"end_date": "2028-09-07"},
        {"end_date": "2028-09-11"},
        {"end_date": [1]},
        {"end_date": b["date"]},
    ],
)
def test_unsupported_period_never_becomes_a_point(bounds):
    span = dict(a, **bounds)
    r = analyze(pages, Script(story, dict(periods=[span]), unchanged))
    e = r["events"][0]
    assert not e["date"] and not e["end_date"] and r["incomplete_chunks"]


def test_context_must_ground_the_gap():
    left = dict(
        brief=[dict(title="Обзор", description="Письмо от 10.09.2028", refs=[1])]
    )
    c = Script(left, dict(events=[a]))
    r = analyze(pages, c)
    assert len(c.calls) == 3 and r["audit"]["pending"] == [b["date"]]


def test_never_inserts_prose_date_without_model_event():
    left = dict(
        brief=[dict(title="События", refs=[1], description="08.09.2028 отправлено")]
    )
    r = analyze(pages, Script(left, dict(events=[b]), unchanged))
    assert r["audit"]["unresolved"] == [a["date"]]
    assert [e["date"] for e in r["events"]] == [b["date"]]
    assert r["incomplete_chunks"]


def test_busy_after_brief_or_first():
    c = Script(story, Busy("429"))
    r = analyze(pages, c)
    assert len(c.calls) == 2 and r["interrupted"] and r["incomplete_chunks"]
    assert r["brief"] and not r["events"]
    c = Script(Busy("429"))
    with pytest.raises(Busy):
        analyze(pages, c)
    assert len(c.calls) == 1


def test_interrupted_reserve_is_terminal():
    c = Script(story, empty, Busy("429"))
    r = analyze(pages, c)
    assert len(c.calls) == 3 and r["interrupted"] and r["incomplete_chunks"]
    assert len(r["raw_answers"]) == 2 and r["stage_metrics"][-1]["failed"]


@pytest.mark.parametrize(
    "broken",
    [
        '{"events":[],"events":[]}',
        r'{"events":[{"title":"\u0000","refs":[1]}]}',
        r'{"events":[{"title":"\ud800","refs":[1]}]}',
        {"events": "wrong"},
        "{",
        OutputLimit("Обрезано"),
        dict(events=[dict(a, refs=[False])]),
    ],
)
@pytest.mark.parametrize("first", [True, False])
def test_only_damaged_role_is_restored(first, broken):
    c = Script(broken, register, story) if first else Script(story, broken, register)
    r = analyze(pages, c)
    assert [p for p, t in c.calls] == [
        BRIEF,
        CALENDAR,
        BRIEF_RETRY if first else CALENDAR_RETRY,
    ]
    assert len(c.discarded) == 1 and len(c.calls) == 3
    assert r["incomplete_chunks"] and len(r["events"]) == 2 and r["brief"]
    assert r["audit"]["review"]["status"] == "skipped"


def test_empty_story_recovered_even_when_dates_found():
    c = Script(empty, register, story)
    r = analyze(pages, c)
    assert (
        r["brief"]
        and r["incomplete_chunks"]
        and r["review_reasons"] == ["invalid_brief"]
    )


def test_failed_role_preserves_other():
    c = Script(story, "{", "{")
    r = analyze(pages, c)
    assert r["brief"] and not r["events"] and r["incomplete_chunks"]
    assert len(c.calls) == 3


def test_no_unbounded_retry_and_no_success_on_invalid_data():
    c = Script("bad", OutputLimit(), empty)
    with pytest.raises(ValueError):
        analyze(pages, c)
    assert len(c.calls) == 3


def test_invalid_undated_metadata_survives_noop_review():
    c = Script(
        dict(story, events=[dict(title="Обращение", refs=[1], participant=[])]),
        register,
    )
    r = analyze(pages, c)
    assert len(c.calls) == 3 and r["validation_warnings"]


def test_date_free_corpus_has_no_addressable_date_repair():
    c = Script(dict(brief=[dict(title="Обстоятельства", refs=[1])]), dict(events=[a]))
    r = analyze([source(1, "Заявление рассматривается.")], c)
    assert len(c.calls) == 3 and not r["events"][0]["date"] and r["validation_warnings"]


def test_invalid_date_corrected_only_in_unchanged_supported_entry():
    broken = dict(a, date="2202-08-03")
    c = Script(
        story,
        dict(events=[broken, b]),
        dict(changes=[dict(added(a), op="replace", target="BE1")]),
    )
    r = analyze(pages, c)
    assert len(r["events"]) == 2 and [e["date"] for e in r["events"]] == [
        a["date"],
        b["date"],
    ]
    assert not r["validation_warnings"] and r["events"][0]["draft_ids"] == [
        "BE1",
        "C1",
    ]


def test_correct_entirely_wrong_citation_in_same_document():
    bad = dict(a, refs=[2])
    c = Script(
        story,
        dict(events=[bad]),
        dict(
            changes=[
                dict(op="cite", target="BE1", refs=[1], reason="Исправлена ссылка")
            ]
        ),
    )
    result = analyze(pages, c)
    assert not result["validation_warnings"]
    assert result["events"][0]["source_id"] == "D1S1"


def test_replacement_does_not_move_fact_to_another_document():
    ss = [source(1, "Справка выдана."), source(1, "Копия получена 10.09.2028.", 2)]
    c = Script(
        story,
        dict(events=[dict(b, refs=[1])]),
        dict(
            changes=[dict(op="cite", target="BE1", refs=[2], reason="Другой документ")]
        ),
    )
    result = analyze(ss, c)
    assert result["incomplete_chunks"] and not result["events"][0]["date"]


def test_identical_payload_in_both_roles_only_one_visible_entry():
    left = dict(
        story,
        events=[
            dict(
                title=a["title"],
                status=a["status"],
                participant=a["participant"],
                refs=[1],
            )
        ],
    )
    result = analyze(pages, Script(left, register))
    assert len(result["events"]) == 2 and len(result["positions"]) == 1
    assert result["events"][0]["draft_ids"] == ["BE2", "AE1"]


def test_date_only_retry_does_not_impersonate_story():
    result = analyze(pages, Script(empty, register, dict(events=[a])))
    assert result["incomplete_chunks"] and not result["brief"]
    assert len(result["events"]) == 2
