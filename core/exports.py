"""Structured reports, original source references and explicit review caveats."""

from io import BytesIO
from pathlib import Path
import os
from xml.sax.saxutils import escape
from .reading import period_label


def brief_refs(item):
    """Keep distinct source excerpts in the order used by the summary."""
    seen = set()
    for ref in [item, *item.get("supports", [])]:
        key = (ref.get("source_id"), ref.get("quote"))
        if key[0] and key not in seen:
            yield ref
            seen.add(key)


def review_notice(result):
    """Show a notice only if the final review did not run or failed."""
    audit = result.get("audit")
    review = audit.get("review") if isinstance(audit, dict) else None
    if not isinstance(review, dict):
        return ""
    if review.get("status") == "skipped" and result.get("interrupted"):
        return "Анализ прерван до итоговой сверки. Показаны доступные сведения."
    if review.get("status") in ("failed", "skipped"):
        return "Итоговая сверка выводов не выполнена."
    return ""


def sections(result):
    yield "title", result["title"]
    yield "sub", "Автоматический черновик · Судебная хронология"
    notice = review_notice(result)
    if notice:
        yield "body", notice
    elif result.get("interrupted"):
        yield "body", "Анализ был прерван. Отчёт содержит доступную часть сведений."
    if result.get("brief"):
        yield "h1", "Суть дела"
        for item in result["brief"]:
            yield "h2", item["title"]
            if item.get("description") and item["description"] != item["title"]:
                yield "body", item["description"]
            citations = dict.fromkeys(
                ref["source"] for ref in brief_refs(item) if ref.get("source")
            )
            status = item.get("status")
            if status and status != "Не определено":
                citations = dict.fromkeys([status, *citations])
            if citations:
                yield "sub", " · ".join(citations)
    for c in result.get("cards", []):
        if c.get("fields"):
            yield "h1", "Сведения о деле"
            for key, value in c["fields"].items():
                if key != "Расчёт с госпошлиной":
                    yield "body", key + " — " + value
        if c.get("order"):
            yield "h1", "Итог решения"
            yield "body", c["order"]
            yield "sub", c["file"] + " · " + c["order_page"]

    if result["events"]:
        yield "h1", "Хронология"
    for e in sorted(result["events"], key=lambda x: (not bool(x["date"]), x["date"], x["id"])):
        yield "h2", period_label(e) + " · " + e["title"]
        details = " · ".join(x for x in [e.get("status"), e.get("participant"), e.get("temporal_text")] if x)
        if details:
            yield "sub", details
        yield "body", e["description"]
        if not e.get("quote_verified"):
            yield "sub", "Источник не подтверждён."
        if e["evidence"]:
            yield "sub", "Упоминаются в тексте · " + ", ".join(e["evidence"])
        if e["quote_verified"] and e["quote"] != e["description"]:
            yield "quote", e["quote"]
        yield "sub", e["source"]
        for ref in e.get("supports", []):
            if ref.get("source") and (ref["source_id"] != e["source_id"] or ref["quote"] != e["quote"]):
                yield "quote", ref["quote"]
                yield "sub", ref["source"]
    if result.get("positions"):
        yield "h1", "Доводы сторон и суда"
    for item in result.get("positions", []):
        yield "sub", item["role"] + " · " + item["source"]
        if item.get("quote"):
            yield "body", item["text"]
            yield "quote", item["quote"]
        else:
            yield "quote", item["text"]
    for w in result.get("parse_warnings", []):
        yield "sub", w


def docx_report(result):
    from docx import Document
    from docx.shared import Pt, Cm, RGBColor

    d = Document()
    sec = d.sections[0]
    sec.top_margin = Cm(1.9)
    sec.bottom_margin = Cm(1.9)
    sec.left_margin = Cm(2.2)
    sec.right_margin = Cm(2.2)
    sec.page_width = Cm(21)
    sec.page_height = Cm(29.7)
    for n in ("Normal", "Title", "Heading 1", "Heading 2", "Subtitle", "Quote"):
        st = d.styles[n]
        st.font.name = "Arial"
        st.font.size = Pt(
            {"Title": 24, "Heading 1": 17, "Heading 2": 13, "Subtitle": 10, "Quote": 10}.get(n, 11)
        )
        st.font.color.rgb = RGBColor.from_string("146B62" if n.startswith("Heading") else "233743")
    for n in ("Normal", "Subtitle", "Quote"):
        fmt = d.styles[n].paragraph_format
        fmt.space_after = Pt(4)
        fmt.space_before = Pt(0)
        fmt.line_spacing = 1.05
    for n in ("Heading 1", "Heading 2"):
        fmt = d.styles[n].paragraph_format
        fmt.space_before = Pt(8)
        fmt.space_after = Pt(4)
    d.styles["Title"].paragraph_format.space_after = Pt(8)
    for kind, txt in sections(result):
        if txt:
            d.add_paragraph(
                txt,
                style={
                    "title": "Title",
                    "h1": "Heading 1",
                    "h2": "Heading 2",
                    "sub": "Subtitle",
                    "quote": "Quote",
                    "body": "Normal",
                }[kind],
            )
    sec.footer.paragraphs[0].text = "CaseTimeline AI  |  Судебная хронология"
    b = BytesIO()
    d.save(b)
    return b.getvalue()


def pdf_report(result):
    from reportlab.platypus import SimpleDocTemplate, Paragraph
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    roots = [
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
        Path("/System/Library/Fonts/Supplemental"),
        Path("/usr/share/fonts/truetype/dejavu"),
        Path("/usr/share/fonts/truetype/liberation2"),
    ]
    for root in roots:
        for reg, bold in [
            ("arial.ttf", "arialbd.ttf"),
            ("Arial.ttf", "Arial Bold.ttf"),
            ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
            ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf"),
        ]:
            if (root / reg).is_file() and (root / bold).is_file():
                break
        else:
            continue
        break
    else:
        raise ValueError("Для PDF требуется системный шрифт Arial, DejaVu Sans или Liberation Sans.")
    pdfmetrics.registerFont(TTFont("CaseText", str(root / reg)))
    pdfmetrics.registerFont(TTFont("CaseBold", str(root / bold)))
    b = BytesIO()
    doc = SimpleDocTemplate(
        b,
        pagesize=A4,
        leftMargin=48,
        rightMargin=48,
        topMargin=46,
        bottomMargin=50,
        title="CaseTimeline AI",
        author="CaseTimeline AI",
    )
    styles = {}
    for k, size in [("title", 22), ("h1", 16), ("h2", 12), ("sub", 9), ("body", 10), ("quote", 9)]:
        heading = k in ("title", "h1", "h2")
        styles[k] = ParagraphStyle(
            k,
            fontName="CaseBold" if heading else "CaseText",
            fontSize=size,
            leading=size * 1.35,
            spaceAfter=7,
            spaceBefore=10 if heading else 0,
            textColor=colors.HexColor("#146B62" if heading else "#233743"),
            keepWithNext=heading,
            splitLongWords=True,
            leftIndent=10 if k == "quote" else 0,
        )
    from reportlab.platypus import KeepTogether

    story = []
    group = []
    timeline = False
    for kind, text in sections(result):
        if not text:
            continue
        if group and (kind == "h1" or (kind == "h2" and len(group) > 1)):
            story.append(KeepTogether(group))
            group = []
        if kind == "h1":
            timeline = text == "Хронология"
        para = Paragraph(escape(text).replace("\n", "<br/>"), styles[kind])
        if timeline:
            group.append(para)
        else:
            story.append(para)
    if group:
        story.append(KeepTogether(group))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("CaseText", 8)
        canvas.setFillColor(colors.HexColor("#60717A"))
        canvas.drawString(48, 27, "CaseTimeline  ·  Судебная хронология")
        canvas.drawRightString(A4[0] - 48, 27, str(doc.page))
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return b.getvalue()
