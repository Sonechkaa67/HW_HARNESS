"""Local previews only; original uploads are never modified."""

from dataclasses import dataclass
from pathlib import Path
import re
import hashlib
import pymupdf


@dataclass(frozen=True)
class Original:
    index: int
    name: str
    data: bytes

    @property
    def sha256(self):
        return hashlib.sha256(self.data).hexdigest()

    @property
    def mime(self):
        return {
            ".pdf": "application/pdf",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".txt": "text/plain",
            ".doc": "application/msword",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
        }.get(Path(self.name).suffix.lower(), "application/octet-stream")


def original_for_source(source, originals):
    m = re.fullmatch(r"D(\d+)S\d+", source.id)
    if not m:
        return None
    return next((o for o in originals if o.index == int(m.group(1)) and o.name == source.filename), None)


def page_number(source):
    m = re.fullmatch(r"стр\. (\d+)", source.locator)
    return int(m.group(1)) if m else None


def preview_pdf(data, number, quote="", zoom=1.5):
    """Returns a PNG and count of highlighted rectangles. Never saves the PDF.
    Only highlight a full literal match (whitespace and line wrapping normalized).
    """
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if not 1 <= number <= len(doc):
            raise ValueError("Страница вне диапазона.")
        page = doc[number - 1]
        clean = " ".join(quote.split())
        hits = []
        visible = " ".join(page.get_text().split())
        if clean not in visible:
            clean = re.sub(r"(?<=\w)\s*-\s*(?=\w)", "-", clean)
        if len(clean) >= 8 and clean in visible:
            hits = page.search_for(clean, quads=True)
        if hits:
            # Changes exist only in the temporary in-memory PDF.
            annot = page.add_highlight_annot(hits)
            annot.set_colors(stroke=(1, 0.76, 0.10))
            annot.set_opacity(0.45)
            annot.update()
        scale = min(max(float(zoom), 0.5), 2.5, 2200 / max(page.rect.width, page.rect.height, 1))
        return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png"), len(
            hits
        )
