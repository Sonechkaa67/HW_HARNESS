import json
from pathlib import Path
from streamlit.testing.v1 import AppTest
from core.providers import Client, ProviderError
from core.prompts import BRIEF, EDITOR
from io import BytesIO
from docx import Document
from pypdf import PdfReader
import pytest

doc = (
    "case.txt",
    "Резолютивная часть решения 12 ноября 2036 года. Дело № А24-45678/2036. РЕШИЛ: взыскать 400 руб.".encode(),
    "text/plain",
)


def summary_answer(text="Взыскано 400 рублей."):
    return json.dumps(
        dict(
            brief=[dict(title="Итог", description=text, refs=[1], status="court")],
            events=[],
        )
    )


@pytest.fixture
def setup(tmp_path, monkeypatch):
    path = tmp_path / "cases.sqlite3"
    monkeypatch.setenv("CASETIMELINE_DB", str(path))
    monkeypatch.setenv("GIGACHAT_AUTH_KEY", "fixture")
    calls = []

    def fake(self, system, user):
        calls.append(self.model)
        self.actual_models.add(self.model)
        assert "Резолютивная часть" in user
        if system == EDITOR:
            return json.dumps({"changes": []})
        if system == BRIEF:
            return summary_answer()
        return json.dumps(
            dict(
                events=[
                    dict(
                        title="Резолютивная часть решения суда",
                        participant="ООО «Истец»",
                        date="2036-11-12",
                        refs=[1],
                        description="Резолютивная часть решения суда",
                        status="court",
                    )
                ]
            )
        )

    monkeypatch.setattr(Client, "complete", fake)
    from streamlit.runtime.media_file_manager import MediaFileManager

    # AppTest doesn't run the browser's download request. Keep the callable
    # associated with each real Streamlit download ID, including across tabs.
    register = MediaFileManager.add_deferred
    generators = {}

    def capture(manager, generator, *args, **kwargs):
        file_id = register(manager, generator, *args, **kwargs)
        generators[file_id] = generator
        return file_id

    monkeypatch.setattr(MediaFileManager, "add_deferred", capture)
    at = AppTest.from_file(
        str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=45
    ).run()
    assert not at.exception
    at.report_generators = generators
    return at, calls


def download(at, label):
    btn = next(b for b in at.download_button if b.label == label)
    return at.report_generators[btn.proto.deferred_file_id]()


def download_reports(at):
    menus = [m for m in at.get("popover") if m.proto.popover.label == "Отчет"]
    assert len(menus) == 1
    assert [b.label for b in menus[0].get("download_button")] == ["Word", "PDF"]
    assert not menus[0].get("button")
    assert not any(b.label == "Markdown" for b in at.download_button)
    buttons = [b for b in at.download_button if b.label in ("Word", "PDF")]
    assert [b.label for b in buttons] == ["Word", "PDF"]
    assert all(b.proto.deferred_file_id for b in buttons)
    return {b.label: download(at, b.label) for b in buttons}


def click(at, label):
    next(b for b in at.button if b.label == label).click().run()
    assert not at.exception


def test_error(setup, monkeypatch):
    at, calls = setup

    def fail(*a):
        calls.append(1)
        raise ProviderError("error")

    monkeypatch.setattr(Client, "complete", fail)
    at.file_uploader[0].set_value(doc).run()
    at.run()
    assert len(calls) == 1
    click(at, "Повторить анализ")
    assert len(calls) == 2


def test_empty_key(setup, monkeypatch):
    at, calls = setup
    monkeypatch.setenv("GIGACHAT_AUTH_KEY", "")
    at.file_uploader[0].set_value(doc).run()
    assert not calls
    assert any(x.value == "Введите ключ GigaChat слева." for x in at.info)
    assert all(x.startswith("GigaChat") for x in at.selectbox(key="model").options)
    at.text_input(key="auth").set_value("fixture").run()
    assert len(calls) == 3


def test_event_type_filters_chart_and_list(setup, monkeypatch):
    at, calls = setup
    complete = Client.complete

    def two_events(self, system, user):
        answer = complete(self, system, user)
        if system in (BRIEF, EDITOR):
            return answer
        data = json.loads(answer)
        data["events"].append(
            dict(
                title="Заключение договора",
                date="2035-02-01",
                refs=[2],
                document="Договор № 7",
                status="court",
            )
        )
        return json.dumps(data)

    monkeypatch.setattr(Client, "complete", two_events)
    text = doc[1] + "\nДоговор № 7 заключён 01.02.2035.".encode()
    at.file_uploader[0].set_value((doc[0], text, doc[2])).run()
    assert not at.exception
    assert [s.label for s in at.tabs[0].selectbox] == ["Тип события"]
    assert at.selectbox(key="kind1").options == ["Все события", "Договор", "Решение"]

    def check_visible(titles):
        assert not at.exception
        timeline = at.tabs[0]
        labels = [x.label for x in timeline.expander]
        assert "Суть дела" in labels
        assert [x.split("　·　", 1)[1] for x in labels if "　·　" in x] == titles
        chart = json.loads(timeline.get("plotly_chart")[0].proto.spec)
        ticks = chart["layout"]["yaxis"]["ticktext"]
        assert [s.split("<br>")[0] for s in ticks] == titles

    titles = ["Заключение договора", "Резолютивная часть решения суда"]
    check_visible(titles)
    at.selectbox(key="kind1").select("Договор").run()
    check_visible(titles[:1])
    assert any(x.value == "Договор № 7" for x in at.tabs[0].text)
    at.selectbox(key="kind1").select("Все события").run()
    check_visible(titles)
    assert len(calls) == 3


def test_summary_without_events_has_no_filter(setup, monkeypatch):
    at, calls = setup
    complete = Client.complete

    def summary_only(self, system, user):
        answer = complete(self, system, user)
        if system in (BRIEF, EDITOR):
            return answer
        return json.dumps({"events": [], "no_dates": "В материалах не указаны даты."})

    monkeypatch.setattr(Client, "complete", summary_only)
    text = "Резолютивная часть решения. Взыскано 400 рублей.".encode()
    at.file_uploader[0].set_value((doc[0], text, doc[2])).run()
    assert not at.exception and len(calls) == 3
    timeline = at.tabs[0]
    assert not timeline.selectbox and not timeline.get("plotly_chart")
    assert [item.label for item in timeline.expander] == ["Суть дела"]
    assert any(x.value == "Взыскано 400 рублей." for x in timeline.text)


@pytest.mark.parametrize("change_key", [False, True])
def test_resume_after_interrupted_analysis(setup, monkeypatch, change_key):
    from core.providers import Busy

    at, calls = setup
    fake = Client.complete
    interrupted = False

    def run(self, system, user):
        nonlocal interrupted
        digest = self.cache_key(system, user)
        if digest in self.cache:
            return self.cache[digest][0]
        if len(calls) == 1 and not interrupted:
            interrupted = True
            raise Busy("429")
        text = fake(self, system, user)
        self.cache[digest] = (text, self.model)
        return text

    monkeypatch.setattr(Client, "complete", run)
    at.file_uploader[0].set_value([doc, ("other.txt", doc[1], doc[2])]).run()
    assert not at.exception and at.session_state.result["interrupted"]
    assert len(calls) == 1
    if change_key:
        at.text_input(key="auth").set_value("another key").run()
    click(at, "Продолжить анализ")
    assert len(calls) == (4 if change_key else 3)
    assert not at.session_state.result["incomplete_chunks"]
    assert at.session_state.result["usage"]["parse_seconds"] == 0
    assert "resume" not in at.session_state
    assert "another key" not in json.dumps(at.session_state.result, ensure_ascii=False)


def test_pdf_timers(setup, monkeypatch):
    import pymupdf

    at, calls = setup
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((20, 50), "Decision dated 12.11.2036")
        source = pdf.tobytes()

    def sample(self, system, user):
        calls.append(self.model)
        if system == EDITOR:
            return json.dumps({"changes": []})
        if system == BRIEF:
            return summary_answer("Вынесено решение.")
        return json.dumps(
            {
                "events": [
                    {
                        "title": "Решение",
                        "description": "Вынесено решение",
                        "date": "2036-11-12",
                        "refs": [1],
                    }
                ]
            }
        )

    monkeypatch.setattr(Client, "complete", sample)
    at.file_uploader[0].set_value(("decision.pdf", source, "application/pdf")).run()
    assert not at.exception
    metrics = at.session_state.result["usage"]
    assert (
        metrics["processing_seconds"]
        >= metrics["parse_seconds"]
        == metrics["pdf_seconds"]
        > 0
    )


def test_failure_of_one_format_keeps_others_available(setup, monkeypatch):
    import core.exports as exports

    at, calls = setup

    def missing_font(_):
        raise ValueError("Шрифт не найден.")

    monkeypatch.setattr(exports, "pdf_report", missing_font)
    at.file_uploader[0].set_value(doc).run()
    assert not at.exception and not at.error and len(calls) == 3
    with pytest.raises(ValueError, match="Шрифт не найден"):
        download(at, "PDF")
    assert download(at, "Word").startswith(b"PK")


def test_incomplete_case_has_no_generic_banner(setup):
    from core.exports import sections

    at, calls = setup
    at.file_uploader[0].set_value(doc).run()
    result = at.session_state.result
    result.update(incomplete_chunks=[1], audit={})
    at.run()
    assert not at.exception and len(calls) == 3
    assert at.session_state.result["incomplete_chunks"]
    assert not any("Часть сведений не удалось" in w.value for w in at.warning)
    assert not any("Часть сведений не удалось" in line for _, line in sections(result))


def test_tabs_reports_and_new_case(setup):
    at, calls = setup
    at.file_uploader[0].set_value(doc).run()
    assert not at.exception
    assert [t.label for t in at.tabs] == [
        "Хронология",
        "Решение",
        "Материалы дела",
    ]
    assert len(at.selectbox(key="model").options) == 4
    assert not at.checkbox
    assert "cache_key" not in at.session_state.result
    assert "fixture" not in json.dumps(at.session_state.result, ensure_ascii=False)
    assert all(x.label != "Данные анализа" for x in at.expander)
    assert "downloads" not in at.session_state
    assert [x.value for x in at.tabs[2].subheader].count("Текст документа") == 1
    assert at.selectbox(key="source-1").proto.label_visibility.value == 2
    assert {"Word", "PDF", "case.txt"} == {
        b.label for b in at.download_button
    }
    files = download_reports(at)
    word = Document(BytesIO(files["Word"]))
    pdf = PdfReader(BytesIO(files["PDF"]))
    assert "Взыскано 400 рублей." in " ".join(p.text for p in word.paragraphs)
    assert "Взыскано 400 рублей." in " ".join(p.extract_text() for p in pdf.pages)
    assert len(calls) == 3
    click(at, "Новое дело")
    assert not at.session_state.result and not at.session_state.sources
    assert not at.session_state.originals and not at.download_button
    assert "downloads" not in at.session_state and "resume" not in at.session_state
    assert len(calls) == 3


def test_separate_sessions_even_with_same_file_name(setup, tmp_path, monkeypatch):
    first, calls = setup
    monkeypatch.setenv("GIGACHAT_AUTH_KEY", "")
    second = AppTest.from_file(
        str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=45
    ).run()
    second.report_generators = first.report_generators
    first.text_input(key="auth").set_value("test-key-one").run()
    first.file_uploader[0].set_value(doc).run()
    assert not first.exception
    second.run()
    assert not second.session_state.result and not second.text_input(key="auth").value
    second.text_input(key="auth").set_value("test-key-two").run()
    other = (doc[0], doc[1].replace(b"45678", b"94521"), doc[2])
    second.file_uploader[0].set_value(other).run()
    first.run()
    for app, own, foreign in [(first, "45678", "94521"), (second, "94521", "45678")]:
        assert not app.exception and app.session_state.result
        content = json.dumps(app.session_state.result, ensure_ascii=False)
        assert own in content and foreign not in content and "test-key-" not in content
        assert own in app.session_state.originals[0].data.decode()
        word = Document(BytesIO(download_reports(app)["Word"]))
        text = " ".join(p.text for p in word.paragraphs)
        assert own in text and foreign not in text
    click(first, "Новое дело")
    second.run()
    assert second.session_state.result and not first.session_state.result
    first.file_uploader[0].set_value(other).run()
    assert len(calls) == 9
    assert not (tmp_path / "cases.sqlite3").exists()


def test_reset_drops_partial_answers(setup, monkeypatch):
    from core.providers import Busy

    at, calls = setup
    fake = Client.complete

    def stop_after_first(self, system, user):
        if system != BRIEF:
            raise Busy("429")
        return fake(self, system, user)

    monkeypatch.setattr(Client, "complete", stop_after_first)
    at.file_uploader[0].set_value(doc).run()
    assert at.session_state.result["interrupted"] and "resume" in at.session_state
    click(at, "Новое дело")
    assert "invalid_answers" not in at.session_state and not at.session_state.originals
    assert "resume" not in at.session_state and "downloads" not in at.session_state

def test_no_debug_download_on_invalid_response(setup, monkeypatch):
    at, calls = setup

    def broken(self, system, user):
        calls.append(self.model)
        return "not JSON"

    monkeypatch.setattr(Client, "complete", broken)
    at.file_uploader[0].set_value(doc).run()
    assert at.error and not at.exception
    assert not at.download_button and "invalid_answers" not in at.session_state
    assert any(b.label == "Повторить анализ" for b in at.button)
