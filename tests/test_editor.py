"""Editorial integrity on unrelated synthetic materials. No network calls."""

import json
from copy import deepcopy

import pytest

from core.chronology import analyze
from core.editor import apply_review, plan_review
from core.exports import review_notice
from core.fragments import Dossier
from core.ledger import read_batch
from core.prompts import BRIEF, CALENDAR, EDITOR
from core.providers import Busy, OutputLimit

from .test_chronology import Script, source, story, register, a, b, pages, empty

# A non-monetary dispute. The original statement is a party's assertion.
texts = [
    source(1, "Автор потребовал снять публикацию и опубликовать ответ."),
    source(2, "Ответчик оспаривал авторство. Подлинник подтверждает авторство."),
    source(3, "Суд обязал снять публикацию. В публикации ответа отказано."),
]
claim = dict(title="Иск", description=texts[0].text, status="claim", refs=[1])
decision = dict(
    title="Исход спора", description=texts[2].text, status="court", refs=[3]
)
wrong = dict(decision, description="Заявление удовлетворено полностью.")
initial = dict(
    brief=[claim, wrong], events=[dict(title="Представлен подлинник", refs=[2])]
)
fix = dict(
    decision, op="replace", target="AS2", reason="Упущен отказ по одному требованию."
)
add = dict(
    op="add",
    group="brief",
    reason="Нет оценки возражения",
    title="Авторство",
    description=texts[1].text,
    status="court",
    refs=[2],
)


def review(*changes, ss=texts, left=initial, right=empty):
    client = Script(left, right, {"changes": list(changes)})
    result = analyze(ss, client)
    assert len(client.calls) == 3 and client.calls[-1][0] == EDITOR
    return result, result["audit"]["review"]


def test_editor_sees_both_drafts_and_original_even_with_no_dates():
    client = Script(initial, empty, dict(changes=[fix, add]))
    original = deepcopy(initial)
    r = analyze(texts, client)
    assert [p for p, _ in client.calls] == [BRIEF, CALENDAR, EDITOR]
    assert client.calls[0][1] == client.calls[1][1]
    packet = client.calls[2][1]
    assert packet.startswith(Dossier(texts).text({1, 2, 3}))
    assert all(x in packet for x in ["AS1", "AS2", wrong["description"], "AE1"])
    assert "AS1" not in client.calls[1][1]
    audit = r["audit"]["review"]
    assert audit["status"] == "applied" and audit["scope"] == "full"
    assert [s["description"] for s in r["brief"]] == [
        claim["description"],
        decision["description"],
        add["description"],
    ]
    assert r["brief"][1]["draft_ids"] == ["AS2", "C1"]
    assert audit["before"]["brief"][1]["description"] == wrong["description"]
    assert r["brief"][1]["quote"] == texts[2].text
    assert r["drafts"]["AS2"] == wrong and r["drafts"]["C1"] == decision
    assert initial == original and len(r["raw_answers"]) == 3
    assert not r["validation_warnings"]


def test_lone_claim_can_gain_outcome_without_rewriting():
    r, rev = review(
        dict(decision, op="add", group="brief", reason="Добавлен итог"),
        left=dict(brief=[claim], events=initial["events"]),
    )
    assert len(rev["before"]["brief"]) == 1
    assert r["brief"][0] == rev["before"]["brief"][0]
    assert r["brief"][1]["description"] == decision["description"]
    assert rev["applied"][0]["op"] == "add"


def test_corrected_authorship_flows_to_positions():
    changed = dict(
        fix,
        target="AS1",
        description="Авторство оспаривалось.",
        status="defense",
        refs=[2],
    )
    r, rev = review(changed)
    assert [p["role"] for p in r["positions"]] == ["Ответчик"]
    assert r["positions"][0]["quote"] == texts[1].text
    assert rev["before"]["brief"][0]["status"] == "Утверждение истца"


@pytest.mark.parametrize(
    "bad",
    [
        dict(fix, target="C1"),
        dict(fix, target="S002"),
        dict(fix, refs=[False]),
        dict(fix, refs=[3, 2222]),
        dict(fix, refs=[]),
        dict(fix, group="events"),
        dict(fix, status="unknown"),
        dict(fix, title=None),
        dict(fix, description=42),
        dict(fix, description="Подписано 10.01.2150."),
        dict(fix, reason=""),
        dict(fix, op="overwrite"),
        dict(fix, quote="Подложный текст"),
        dict(fix, op="cite"),
        dict(fix, keep="AS1"),
        dict(fix, op="add", group="brief"),
        dict(fix, participant={"bad": 1}),
        dict(fix, target=["AS1"]),
        dict(fix, op={}),
        False,
        None,
        "AS1",
        {"changes": [fix]},
    ],
)
def test_bad_proposal_cannot_destroy_source_or_block_independent_change(bad):
    r, rev = review(bad, add)
    assert rev["status"] == "partial" and len(rev["rejected"]) == 1
    assert review_notice(r) == ""
    assert r["brief"][:2] == rev["before"]["brief"]
    assert r["brief"][2]["description"] == add["description"]
    assert not r["audit"]["checked"] and r["incomplete_chunks"]


def test_double_edits_cannot_overwrite_each_other():
    r, rev = review(fix, dict(fix, description="Всё отклонено."))
    assert not rev["applied"] and len(rev["rejected"]) == 2
    assert r["brief"] == rev["before"]["brief"]


@pytest.mark.parametrize(
    "answer", ['{"changes":', "{}", '{"events":[]}', "[1]", Busy("429"), OutputLimit()]
)
def test_failure_never_erases_readings(answer):
    client = Script(initial, empty, answer)
    r = analyze(texts, client)
    rev = r["audit"]["review"]
    assert rev["status"] == "failed"
    assert rev["before"] == dict(brief=r["brief"], events=r["events"])
    assert len(client.calls) == 3 and not r["audit"]["checked"]
    assert bool(r["interrupted"]) == isinstance(answer, Busy)


def test_ordered_deduplication_does_not_infer_similarity_locally():
    dupe = dict(a, title="Отправлено обращение")
    action = dict(op="duplicate", target="BE2", keep="BE1", reason="Одно обращение.")
    r, rev = review(action, ss=pages, left=story, right=dict(events=[a, dupe, b]))
    assert [e["title"] for e in r["events"]] == [a["title"], b["title"]]
    assert len(rev["before"]["events"]) == 3
    for new_keep in ["BE2", "BE3", "AS1", "Missing"]:
        r, rev = review(
            dict(action, keep=new_keep),
            ss=pages,
            left=story,
            right=dict(events=[a, dupe, b]),
        )
        assert len(r["events"]) == 3 and rev["rejected"]
    r, rev = review(
        action,
        ss=pages,
        left=story,
        right=dict(events=[a, dict(dupe, document="Отдельное заявление")]),
    )
    assert len(r["events"]) == 2 and rev["rejected"]


def test_removal_requires_visible_evidence_and_cannot_clear_a_section():
    action = dict(op="remove", target="AS2", refs=[3], reason="Запись не подтверждена.")
    r, rev = review(action)
    assert [s["title"] for s in r["brief"]] == [claim["title"]]
    assert r["audit"]["review"]["before"]["brief"][1]["title"] == decision["title"]
    r, rev = review(dict(action, refs=[1]))
    assert len(r["brief"]) == 2 and rev["rejected"]
    r, rev = review(action, dict(action, target="AS1", refs=[1]))
    assert len(r["brief"]) == 2 and len(rev["rejected"]) == 2
    r, rev = review(dict(action, target="AE1", refs=[2]))
    assert r["events"] == rev["before"]["events"] and rev["rejected"]


def test_missing_period_can_be_added_but_boundaries_must_have_sources():
    patch = dict(
        op="add",
        group="periods",
        refs=[1],
        date_refs=[2],
        title="Доставка",
        description="Период пересылки",
        status="process",
        reason="Пропуск",
        date=a["date"],
        end_date=b["date"],
    )
    r, rev = review(patch, ss=pages, left=story, right=register)
    assert rev["applied"] and r["events"][1]["temporal_type"] == "period"
    for broken in [
        dict(patch, date_refs=[]),
        dict(patch, end_date=""),
        dict(patch, end_date="2027-01-03"),
    ]:
        r, rev = review(broken, ss=pages, left=story, right=register)
        assert rev["rejected"] and r["events"] == rev["before"]["events"]


def test_duplicate_cycle_has_no_effect():
    one = dict(op="duplicate", target="AS1", keep="AS2", reason="Повтор")
    r, rev = review(
        one,
        dict(one, target="AS2", keep="AS1"),
        left=dict(initial, brief=[claim, dict(claim, title="Заявление")]),
    )
    assert len(rev["rejected"]) == 2 and r["brief"] == rev["before"]["brief"]


def test_repaired_calendar_leaves_editor_budget():
    client = Script(
        story,
        '{"events":[{"title":"Получено","date":"2028-09-10","refs":[2]]]}',
        dict(changes=[]),
    )
    r = analyze(pages, client)
    assert r["audit"]["review"]["status"] == "unchanged" and len(r["events"]) == 1
    assert client.calls[-1][0] == EDITOR
    assert r["stage_metrics"][1]["repairs"][0]["after"] == "}"
    assert r["raw_answers"][1].endswith("]]]}")


def test_fully_grounded_noop_is_identity():
    doc = Dossier(pages)
    records = read_batch(story, doc, doc.keys, "A", "brief") + read_batch(
        register, doc, doc.keys, "B", "calendar"
    )
    plan = plan_review(doc, records)
    final, applied, rejected, drafts = apply_review(doc, plan, records, [])
    assert final == records and not applied and not rejected and not drafts
    assert json.loads(plan.extra.splitlines()[-1])["partial"] is False


def test_wrong_day_must_not_survive_by_inheriting_old_date_refs():
    r, rev = review(
        dict(op="cite", target="BE1", refs=[2], reason="Новый источник"),
        ss=pages,
        left=story,
        right=dict(events=[dict(a, date_refs=[1])]),
    )
    assert rev["rejected"] and r["events"][0]["source_id"] == "D1S1"


@pytest.mark.parametrize(
    "other",
    [dict(participant="Иная сторона"), dict(status="defense"), dict(time="document")],
)
def test_shared_date_is_not_proof_of_duplicate(other):
    r, rev = review(
        dict(op="duplicate", target="BE1", keep="BE2", reason="Убрать повтор"),
        ss=pages,
        left=story,
        right=dict(events=[a, dict(a, **other)]),
    )
    assert len(r["events"]) == 2 and rev["rejected"]


def test_replacement_does_not_consume_another_event():
    acted = dict(a, description=a["title"])
    different = dict(b, description=b["title"])
    for intended in (different, dict(different, title="Факт получения")):
        r, rev = review(
            dict(intended, op="replace", target="BE1", reason="Другое прочтение"),
            ss=pages,
            left=story,
            right=dict(events=[acted, different]),
        )
        assert rev["rejected"] and r["events"] == rev["before"]["events"]
    same_date = dict(acted, title="Проверка конверта")
    r, rev = review(
        dict(same_date, op="replace", target="BE1", reason="Другая запись"),
        ss=pages,
        left=story,
        right=dict(events=[acted, same_date]),
    )
    assert rev["rejected"] and len(r["events"]) == 2


def test_digits_on_unrelated_page_are_not_support_for_a_new_amount():
    ss = [
        source(1, "Суд взыскал 34 815 руб. 37 коп."),
        source(2, "В иных требованиях на 350 рублей отказано."),
    ]
    patch = dict(fix, description="Взыскано 34 815,37 руб.", refs=[1])
    r, rev = review(
        patch, ss=ss, left=dict(initial, brief=[claim, dict(wrong, refs=[1])])
    )
    assert rev["applied"] and r["brief"][1]["description"] == patch["description"]
    r, rev = review(
        dict(patch, description="Взыскано 350 руб."),
        ss=ss,
        left=dict(initial, brief=[claim, dict(wrong, refs=[1])]),
    )
    assert rev["rejected"] and r["brief"] == rev["before"]["brief"]
