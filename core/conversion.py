"""Optional local OCR and legacy Word conversion. Never sends files over network."""

import os, shutil, subprocess, tempfile
from pathlib import Path
import pymupdf


def executable(name, env, windows):
    paths = [os.getenv(env), shutil.which(name)]
    if os.name == "nt":
        paths.extend(str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / p) for p in windows)
    return next((p for p in paths if p and Path(p).is_file()), None)


def tesseract_path():
    return executable("tesseract", "TESSERACT_CMD", ["Tesseract-OCR/tesseract.exe"])


def office_path():
    return executable("libreoffice", "SOFFICE_CMD", ["LibreOffice/program/soffice.exe"]) or shutil.which(
        "soffice"
    )


def ocr_image(data):
    exe = tesseract_path()
    if not exe:
        raise ValueError("OCR: установите Tesseract с языками rus и eng (см. README).")
    with tempfile.TemporaryDirectory() as temp:
        img = Path(temp) / "page.png"
        img.write_bytes(data)
        try:
            p = subprocess.run(
                [exe, str(img), "stdout", "-l", "rus+eng", "--psm", "3"],
                capture_output=True,
                timeout=90,
                check=True,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            raise ValueError("OCR не выполнен. Проверьте языки rus/eng и установку Tesseract.") from exc
        return p.stdout.decode("utf-8", errors="replace").strip()


def ocr_pdf_page(data, number):
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        page = doc[number - 1]
        zoom = min(2.5, 3000 / max(page.rect.width, page.rect.height, 1))
        return ocr_image(page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("png"))


def doc_to_docx(data):
    exe = office_path()
    if not exe:
        raise ValueError("Для DOC установите LibreOffice или сохраните документ как DOCX в Word.")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        src = root / "original.doc"
        src.write_bytes(data)
        try:
            subprocess.run(
                [
                    exe,
                    "-env:UserInstallation=" + (root / "profile").as_uri(),
                    "--headless",
                    "--convert-to",
                    "docx",
                    "--outdir",
                    str(root),
                    str(src),
                ],
                capture_output=True,
                timeout=90,
                check=True,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            raise ValueError("Не удалось преобразовать DOC.") from exc
        target = root / "original.docx"
        if not target.is_file():
            raise ValueError("LibreOffice не создал DOCX. Проверьте исходный документ.")
        return target.read_bytes()
