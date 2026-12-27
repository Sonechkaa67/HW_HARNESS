from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import pymupdf
from docx import Document

MAX_BYTES = 20 * 1024 * 1024
MAX_TOTAL_CHARS = 100_000


@dataclass(frozen=True)
class Source:
    id: str
    filename: str
    locator: str
    text: str


def parse_document(
    name: str, data: bytes, index: int, ocr: bool = False
) -> tuple[list[Source], list[str]]:
    if len(data) > MAX_BYTES:
        raise ValueError("Файл превышает 20 МБ.")
    ext = Path(name).suffix.lower()
    pieces, warnings = [], []
    if ext == ".doc":
        from .conversion import doc_to_docx

        data = doc_to_docx(data)
        ext = ".docx"
        warnings.append(f"{name}: DOC преобразован в DOCX для извлечения текста.")
    if ext == ".pdf":
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass:
                raise ValueError("PDF защищён паролем.")
            if len(pdf) > 200:
                raise ValueError("PDF превышает 200 страниц. Разделите документ.")
            for i, page in enumerate(pdf, 1):
                text = page.get_text().strip()
                if ocr and (
                    not text
                    or (
                        len(text) < 90
                        and page.get_images()
                        and not any(len(word) > 5 for word in text.split())
                    )
                ):
                    from .conversion import ocr_pdf_page

                    text = ocr_pdf_page(data, i) or text
                    warnings.append(f"{name}: страница {i} распознана OCR. Сверьте с оригиналом.")
                if not text:
                    warnings.append(
                        f"{name}: страница {i} без читаемого текста. Проверьте скан и установку Tesseract."
                    )
                else:
                    pieces.append((f"стр. {i}", text))
    elif ext == ".docx":
        doc = Document(BytesIO(data))
        # DOCX не имеет стабильной пагинации без движка Word.
        from docx.text.paragraph import Paragraph
        from docx.table import Table

        para = table = 0
        for block in doc.iter_inner_content():
            if isinstance(block, Paragraph):
                para += 1
                if block.text.strip():
                    pieces.append((f"абзац {para}", block.text.strip()))
            elif isinstance(block, Table):
                table += 1
                for j, row in enumerate(block.rows, 1):
                    text = " | ".join(c.text for c in row.cells).strip()
                    if text.strip(" |"):
                        pieces.append((f"таблица {table}, строка {j}", text))
    elif ext in (".png", ".jpg", ".jpeg"):
        if not ocr:
            raise ValueError("Для изображения установите Tesseract с русским языком.")
        from .conversion import ocr_image

        text = ocr_image(data)
        if text:
            pieces.append(("изображение 1", text))
        warnings.append(f"{name}: OCR. Сверяйте с оригиналом.")
    elif ext == ".txt":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1251")
            warnings.append(f"{name}: использована кодировка Windows-1251.")
        for i, line in enumerate(text.splitlines(), 1):
            if line.strip():
                pieces.append((f"строка {i}", line.strip()))
    else:
        raise ValueError("Поддерживаются PDF, DOC, DOCX, TXT, PNG и JPG.")
    if not pieces:
        raise ValueError("Не найден читаемый текст. Для сканов требуется OCR.")
    return [
        Source(f"D{index}S{i}", name, loc, text) for i, (loc, text) in enumerate(pieces, 1)
    ], warnings
