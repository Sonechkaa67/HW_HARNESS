import os
import re
import json
import html
import hashlib
from functools import partial
from time import perf_counter
from pathlib import Path

try:
    import truststore

    truststore.inject_into_ssl()
except ImportError:
    pass
import streamlit as st
from core.reading import category, period_label
from dotenv import load_dotenv
from core.documents import parse_document, MAX_TOTAL_CHARS
from core.chronology import analyze, REVISION
from core.providers import Client, ProviderError
from core.metadata import inventory
from core.exports import brief_refs, docx_report, pdf_report, review_notice
from core.conversion import tesseract_path
from core.viewer import (
    Original,
    original_for_source,
    page_number,
    preview_pdf,
)

load_dotenv(Path(__file__).parent / ".env")

st.set_page_config(page_title="Судебная хронология", layout="wide")
st.markdown(
    """<style>
.block-container {max-width:1200px;padding-top:3.8rem;padding-bottom:4rem}
[data-testid="stSidebar"] {border-right:1px solid #dce5e9}
[data-testid="stMetricValue"] {font-size:1.6rem}
h1 {font-size:1.7rem;font-weight:600;letter-spacing:-.03em}
h2,h3 {letter-spacing:-.015em}
</style>""",
    unsafe_allow_html=True,
)
for key, value in [
    ("result", None),
    ("sources", []),
    ("parse_warnings", []),
    ("revision", 0),
    ("originals", []),
    ("case_title", ""),
]:
    if key not in st.session_state:
        st.session_state[key] = value


def set_result(result, sources, warnings=None, originals=None):
    st.session_state.pop("resume", None)
    st.session_state.result = result
    st.session_state.sources = sources
    st.session_state.parse_warnings = warnings or []
    st.session_state.originals = originals or []
    st.session_state.revision += 1
    st.session_state.case_title = result["title"] if result else ""


state = st.session_state
state.setdefault("generation", 0)
state.setdefault("attempt", None)
if state.get("resume") and state.resume.get("revision") != REVISION:
    state.pop("resume")


def reset_upload():
    state.generation += 1
    state.attempt = None
    state.failure = ""


def finish_analysis():
    reset_upload()
    st.rerun()


def analysis_key(files, model, ocr):
    parts = [
        (Path(f.name).suffix.lower(), hashlib.sha256(f.getbuffer()).hexdigest())
        for f in files
    ]
    return hashlib.sha256(
        json.dumps([REVISION, model, ocr, parts]).encode()
    ).hexdigest()


def process(files, model, key, digest, ocr):
    started = perf_counter()
    if sum(f.size for f in files) > 60 * 1024 * 1024:
        raise ValueError("Общий размер файлов превышает 60 МБ.")
    originals = [Original(i, f.name, f.getvalue()) for i, f in enumerate(files, 1)]
    sources, warnings = [], []
    parse_seconds = pdf_seconds = 0.0
    for o in originals:
        tick = perf_counter()
        pages, notes = parse_document(o.name, o.data, o.index, ocr=ocr)
        elapsed = perf_counter() - tick
        parse_seconds += elapsed
        if Path(o.name).suffix.lower() == ".pdf":
            pdf_seconds += elapsed
        sources.extend(pages)
        warnings.extend(notes)
    if sum(len(s.text) for s in sources) > MAX_TOTAL_CHARS:
        raise ValueError("Больше 100 000 символов. Разделите материалы.")
    docs = inventory(sources, originals)
    if len({d["candidate_cases"][0] for d in docs if d["candidate_cases"]}) > 1:
        raise ValueError(
            "В материалах разные номера дел. Загрузите документы одного дела."
        )
    run_analysis(
        model,
        key,
        digest,
        sources,
        warnings,
        originals,
        docs,
        started=started,
        parse_seconds=parse_seconds,
        pdf_seconds=pdf_seconds,
    )


def run_analysis(
    model,
    key,
    digest,
    sources,
    warnings,
    originals,
    docs,
    *,
    started=None,
    parse_seconds=0.0,
    pdf_seconds=0.0,
):
    if started is None:
        started = perf_counter()
    # Hold successful responses only for retrying an interrupted run in this session.
    scope = os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS")
    identity = (digest, model, scope, hashlib.sha256(key.encode()).digest())
    resume = state.get("resume")
    with Client("GigaChat", key, model, scope) as client:
        client.cache = (
            resume["cache"] if resume and resume["identity"] == identity else {}
        )
        note = st.empty()
        try:
            result = analyze(sources, client, lambda msg: note.caption(msg + "…"))
        finally:
            note.empty()
    result.setdefault("usage", {}).update(
        parse_seconds=round(parse_seconds, 6),
        pdf_seconds=round(pdf_seconds, 6),
        processing_seconds=round(perf_counter() - started, 6),
    )
    result.update(parse_warnings=warnings, inventory=docs, document_id=digest[:12])
    set_result(result, sources, warnings, originals)
    if result.get("interrupted"):
        state.resume = dict(revision=REVISION, identity=identity, cache=client.cache)


with st.sidebar:
    if (state.result or state.get("failure")) and st.button(
        "Новое дело", width="stretch"
    ):
        set_result(None, [])
        reset_upload()
        st.rerun()
    labels = {
        "GigaChat-3-Ultra": "GigaChat Ultra",
        "GigaChat-2-Pro": "GigaChat Pro",
        "GigaChat-2": "GigaChat Lite",
        "GigaChat-2-Max": "GigaChat Max",
    }
    configured = os.getenv("GIGACHAT_MODEL", "GigaChat-3-Ultra")
    model = st.selectbox(
        "Анализ",
        list(labels),
        format_func=labels.get,
        index=list(labels).index(configured) if configured in labels else 0,
        key="model",
    )
    preset = os.getenv("GIGACHAT_AUTH_KEY", "").strip()
    with st.expander("Подключение", expanded=not preset and not state.result):
        key = (
            st.text_input(
                "Authorization key",
                type="password",
                placeholder="Из настроек" if preset else "Ключ GigaChat",
                key="auth",
            ).strip()
            or preset
        )
        if st.button("Проверить подключение", disabled=not key):
            try:
                with Client(
                    "GigaChat",
                    key,
                    model,
                    os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS"),
                ) as c:
                    c.complete("Ответь OK", "Проверка соединения")
                st.success("Соединение установлено")
            except ProviderError as exc:
                st.error(str(exc))


if not state.result:
    st.title("Судебная хронология")
with st.expander(
    "Материалы дела" if not state.result else "Загрузить новое дело",
    expanded=not state.result,
):
    files = st.file_uploader(
        "Материалы дела",
        label_visibility="collapsed",
        type=["pdf", "docx", "doc", "txt", "png", "jpg", "jpeg"],
        accept_multiple_files=True,
        key=f"files{state.generation}",
    )
    if files:
        ocr = (
            bool(tesseract_path())
            if any(
                Path(f.name).suffix.lower() in (".pdf", ".png", ".jpg", ".jpeg")
                for f in files
            )
            else False
        )
        token = analysis_key(files, model, ocr)
        if not key:
            st.info("Введите ключ GigaChat слева.")
        elif token != state.attempt:
            state.attempt = token
            state.failure = "Анализ прерван."
            try:
                with st.spinner("Строим хронологию…"):
                    process(files, model, key, token, ocr)
            except (ValueError, ProviderError) as exc:
                state.failure = str(exc)
            except Exception as exc:
                state.failure = (
                    "Не удалось обработать файл. Проверьте формат. ("
                    + type(exc).__name__
                    + ")"
                )
            else:
                finish_analysis()
        if token == state.attempt and state.get("failure"):
            st.error(state.failure)
            if st.button("Повторить анализ"):
                state.attempt = None
                st.rerun()
    else:
        state.attempt = None
        state.failure = ""

if not state.result:
    st.stop()
r = state.result
notice = review_notice(r)
if r.get("interrupted"):
    st.warning(
        f"{r['interrupted']} " + (notice or "Показана доступная часть хронологии.")
    )
    if state.get("resume"):
        retry_model, digest = state.resume["identity"][1], state.resume["identity"][0]
        if st.button("Продолжить анализ", disabled=not key):
            try:
                run_analysis(
                    retry_model,
                    key,
                    digest,
                    state.sources,
                    state.parse_warnings,
                    state.originals,
                    r["inventory"],
                )
            except (ValueError, ProviderError) as exc:
                st.error(str(exc))
            else:
                finish_analysis()
elif notice:
    st.warning(notice)
for warning in state.parse_warnings:
    st.warning(warning)

events = r["events"]
rev = state.revision
sources = {s.id: s for s in state.sources}
cards = r.get("cards", [])
orders = [
    (sources[part["source_id"]], part["quote"])
    for card in cards
    for part in card.get("order_parts", [])
]
esc = html.escape


def readable(text):
    return re.sub(
        r"обществ(?:о|а|у|ом|е) с ограниченной ответственностью",
        "ООО",
        text,
        flags=re.I,
    )


def source_button(src, quote, key, label=None):
    if not src:
        return
    if st.button(
        label or src.locator,
        key=f"{rev}-{key}",
        type="tertiary",
        icon=":material/description:",
    ):
        show_source(src, quote)


@st.dialog("Источник", width="large")
def show_source(src, quote):
    original = original_for_source(src, state.originals)
    st.caption(src.filename + " · " + src.locator)
    if quote:
        st.text(quote)
    if original:
        st.download_button(
            "Скачать оригинал",
            original.data,
            file_name=original.name,
            on_click="ignore",
        )
        if original.mime == "application/pdf":
            try:
                img, _ = preview_pdf(original.data, page_number(src) or 1, quote)
                st.image(img, width="stretch")
                return
            except Exception:
                pass
    st.text(src.text)


st.markdown(
    """<style>
.ct-case{font-size:1.38rem;line-height:1.35;font-weight:650;margin:0 0 .7rem}
</style>""",
    unsafe_allow_html=True,
)
head, action = st.columns([4, 1])
with head:
    fields = next((c["fields"] for c in cards if c["fields"].get("Дело")), {})
    st.caption(
        " · ".join(
            filter(
                None,
                [
                    fields.get("Суд", "").capitalize(),
                    (
                        fields.get("Дело")
                        if fields.get("Дело") != state.case_title
                        else None
                    ),
                ],
            )
        )
    )
    title = state.case_title.split(" · ", 1)[-1]
    if title.count("«") > title.count("»"):
        title += "»"
    st.markdown('<div class="ct-case">' + esc(title) + "</div>", unsafe_allow_html=True)
with action.popover("Отчет", width="stretch"):
    # Bind this result now. Streamlit runs only the requested export on download.
    st.download_button(
        "Word",
        partial(docx_report, r),
        file_name="case-report.docx",
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        key=f"word-{rev}",
        width="stretch",
        on_click="ignore",
    )
    st.download_button(
        "PDF",
        partial(pdf_report, r),
        file_name="case-report.pdf",
        mime="application/pdf",
        key=f"pdf-{rev}",
        width="stretch",
        on_click="ignore",
    )

timeline, outcome, documents = st.tabs(["Хронология", "Решение", "Материалы дела"])
with outcome:
    if not orders:
        st.caption(
            "Резолютивная часть не выделена. Полный текст доступен в материалах дела."
        )
    for i, (src, q) in enumerate(orders):
        for paragraph in re.split(r" (?=Взыскать с |В удовлетворении требования)", q):
            st.text(paragraph)
        source_button(src, q, "order" + str(i), "Решение · " + src.locator)


def details(e, prefix=""):
    st.text(readable(e["description"]))
    if e.get("temporal_text"):
        st.caption(e["temporal_text"])
    for n, ref in enumerate(e.get("supports", [])):
        if ref["source_id"] in sources and (
            ref["source_id"] != e["source_id"] or ref["quote"] != e["quote"]
        ):
            source_button(
                sources[ref["source_id"]],
                ref["quote"],
                prefix + "support" + e["id"] + str(n),
                ("Дата · " if ref.get("role") == "time" else "Подтверждение · ")
                + sources[ref["source_id"]].locator,
            )
    if not e.get("quote_verified"):
        st.caption("Источник не подтверждён.")
    st.caption(" · ".join([category(e), e["status"]]))
    if e["participant"]:
        st.text("Участники — " + readable(e["participant"]))
    if e["evidence"]:
        st.markdown("**Документы, упомянутые в тексте**")
        for name in e["evidence"]:
            st.text(name)
    src = sources.get(e["source_id"])
    if src:
        q = e["quote"] if e["quote_verified"] else ""
        if q and q != e["description"]:
            st.text("«" + q + "»")
        source_button(
            src,
            q,
            prefix + "event" + e["id"],
            ("Цитата" if q else "Источник") + " · " + src.locator,
        )


with timeline:
    if r.get("brief"):
        with st.expander("Суть дела", expanded=not events):
            for idx, item in enumerate(r["brief"]):
                st.html("<strong>" + esc(item["title"]) + "</strong>")
                if item.get("description") and item["description"] != item["title"]:
                    st.text(item["description"])
                if item.get("status") and item["status"] != "Не определено":
                    st.caption(item["status"])
                with st.container(horizontal=True):
                    for n, ref in enumerate(brief_refs(item)):
                        src = sources.get(ref["source_id"])
                        if src:
                            source_button(
                                src,
                                ref.get("quote", ""),
                                f"brief-{idx}-{n}",
                                (
                                    src.locator
                                    if len(cards) < 2
                                    else src.filename + " · " + src.locator
                                ),
                            )
    filtered = events
    kind = None
    if events:
        kind = st.selectbox(
            "Тип события",
            ["Все события", *sorted({category(e) for e in events})],
            key=f"kind{rev}",
            width=320,
        )
        if kind != "Все события":
            filtered = [e for e in events if category(e) == kind]
    dated = [e for e in filtered if e["date"]]
    if dated:
        with st.expander("Диаграмма Ганта", expanded=True):
            from core.chart import gantt

            fig = gantt(dated)
            st.caption(
                "На шкале показаны только даты событий. Промежутки между ними сжаты."
            )
            selection = st.plotly_chart(
                fig,
                config={"displayModeBar": False},
                on_select="rerun",
                selection_mode="points",
                key=f"chart{rev}-{kind}",
            )
            if selection.selection.points:
                choice = selection.selection.points[-1].get("customdata")
                selected = next((e for e in dated if e["id"] == choice), None)
                if selected:
                    with st.container(border=True):
                        st.text(period_label(selected) + " · " + selected["title"])
                        details(selected, "chart")
    if not events and not r.get("interrupted"):
        if r.get("brief") and r.get("audit", {}).get("no_dates"):
            st.text(r["audit"]["no_dates"])
        else:
            st.caption(
                "Отдельные события не выделены. Полный текст доступен в материалах дела."
            )
    for e in filtered:
        label = period_label(e) + "　·　" + e["title"]
        with st.expander(
            label,
            icon=":material/attach_file:" if e["evidence"] else ":material/event:",
        ):
            details(e)

with documents:
    for i, o in enumerate(state.originals):
        st.download_button(
            o.name, o.data, file_name=o.name, key=f"orig{rev}-{i}", on_click="ignore"
        )
    for card in cards:
        if card["fields"]:
            st.table(
                [{"Реквизит": k, "Значение": v} for k, v in card["fields"].items()]
            )
        if card["rules"]:
            st.subheader("Сроки и порядок обжалования")
            for rule in card["rules"]:
                st.text(rule["text"])
    rows = [
        {
            "Упоминание": name,
            "Событие": e["title"],
            "Источник": e["source"],
        }
        for e in events
        for name in e["evidence"]
    ]
    if rows:
        st.dataframe(rows, hide_index=True)
    if sources:
        st.subheader("Текст документа", anchor=False)
        sid = st.selectbox(
            "Страница или фрагмент документа",
            list(sources),
            key=f"source-{rev}",
            label_visibility="collapsed",
            format_func=lambda x: sources[x].filename + " · " + sources[x].locator,
        )
        st.text(sources[sid].text)
