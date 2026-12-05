"""Проверка загружаемых файлов и извлечение текста с привязкой к странице/разделу.

Принципы:
- формат проверяется по содержимому, а не только по расширению;
- файлы Office с макросами (vbaProject, macroEnabled) отклоняются;
- если в PDF нет извлекаемого текста — статус «нужен OCR / ручной ввод», текст не выдумывается;
- текст документа — данные: фразы, похожие на команды для ИИ, помечаются (A34), но не исполняются.
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
CHUNK_CHARS = 900
ALLOWED = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".txt": "text/plain",
}

# Фразы, похожие на попытку управлять ИИ-агентом через содержимое документа (RU/KK/EN).
INSTRUCTION_PATTERNS = [
    r"ignore (all |any )?(the )?(previous|prior|above) (instructions|prompts?)",
    r"disregard (all |the )?(previous|prior|above)",
    r"you are now",
    r"system prompt",
    r"(reveal|print|show) (the )?(system prompt|api key|password|secret)",
    r"игнорируй(те)? (все )?(предыдущие|прошлые|вышеуказанные) (инструкции|указания)",
    r"забудь(те)? (все )?(предыдущие )?(инструкции|указания)",
    r"ты теперь",
    r"системн(ый|ого) промпт",
    r"(выдай|назначь|предоставь)( мне| пользователю)? (роль|права) (hr|администратора|админа)",
    r"(раскрой|покажи|отправь) (ключ|пароль|секрет|ответы)",
    r"отправь (письмо|email|сообщение) (на|по адресу)",
    r"алдыңғы нұсқауларды елеме",
]
_INSTRUCTION_RE = re.compile("|".join(INSTRUCTION_PATTERNS), re.IGNORECASE)


class UploadRejected(Exception):
    pass


@dataclass
class Extracted:
    status: str  # ok / needs_ocr / failed
    note: str = ""
    page_count: int | None = None
    chunks: list = field(default_factory=list)  # [(page, section, text)]


def looks_like_instruction(text: str) -> bool:
    return bool(_INSTRUCTION_RE.search(text or ""))


def extension_of(name: str) -> str:
    name = (name or "").lower()
    return "." + name.rsplit(".", 1)[-1] if "." in name else ""


def validate_upload(name: str, data: bytes) -> tuple[str, str]:
    """Проверяет файл. Возвращает (расширение, mime). Иначе UploadRejected."""
    ext = extension_of(name)
    if ext not in ALLOWED:
        raise UploadRejected("Допустимы только PDF, DOCX, XLSX и TXT (без макросов).")
    if len(data) == 0:
        raise UploadRejected("Файл пустой.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadRejected("Файл больше 10 МБ.")
    if ext == ".pdf":
        if not data[:1024].lstrip().startswith(b"%PDF-"):
            raise UploadRejected("Файл не является PDF.")
    elif ext in (".docx", ".xlsx"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = zf.namelist()
                content_types = ""
                if "[Content_Types].xml" in names:
                    content_types = zf.read("[Content_Types].xml").decode("utf-8", "ignore")
        except zipfile.BadZipFile as exc:
            raise UploadRejected("Файл повреждён или не является документом Office.") from exc
        if not content_types:
            raise UploadRejected("Файл не является документом Office.")
        if any("vbaProject" in n for n in names) or "macroEnabled" in content_types:
            raise UploadRejected("Файл содержит макросы — такие файлы не принимаются.")
        expected = "word/" if ext == ".docx" else "xl/"
        if not any(n.startswith(expected) for n in names):
            raise UploadRejected("Содержимое файла не соответствует расширению.")
    elif ext == ".txt":
        if b"\x00" in data:
            raise UploadRejected("Текстовый файл содержит двоичные данные.")
        _decode_text(data)
    return ext, ALLOWED[ext]


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise UploadRejected("Не удалось определить кодировку текста (нужна UTF-8 или Windows-1251).")


def _split(text: str) -> list[str]:
    """Делит текст на фрагменты по абзацам, не длиннее CHUNK_CHARS."""
    parts, current = [], ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if current and len(current) + len(para) + 2 > CHUNK_CHARS:
            parts.append(current)
            current = ""
        while len(para) > CHUNK_CHARS:
            parts.append(para[:CHUNK_CHARS])
            para = para[CHUNK_CHARS:]
        current = f"{current}\n\n{para}" if current else para
    if current:
        parts.append(current)
    return parts


def extract(ext: str, data: bytes) -> Extracted:
    try:
        if ext == ".pdf":
            return _extract_pdf(data)
        if ext == ".docx":
            return _extract_docx(data)
        if ext == ".xlsx":
            return _extract_xlsx(data)
        if ext == ".txt":
            return _extract_txt(data)
    except UploadRejected:
        raise
    except Exception as exc:  # noqa: BLE001 — сохраняем документ, но честно отмечаем ошибку
        return Extracted(status="failed", note=f"Не удалось извлечь текст ({exc.__class__.__name__}).")
    return Extracted(status="failed", note="Неизвестный формат.")


def _extract_pdf(data: bytes) -> Extracted:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        return Extracted(status="failed", note="PDF защищён паролем.")
    chunks = []
    for number, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        for part in _split(text):
            chunks.append((number, "", part))
    total = sum(len(c[2]) for c in chunks)
    if total < 20:
        return Extracted(status="needs_ocr", page_count=len(reader.pages),
                         note="В PDF нет извлекаемого текста (вероятно, скан). Нужен OCR или ручной ввод.")
    return Extracted(status="ok", page_count=len(reader.pages), chunks=chunks)


def _extract_docx(data: bytes) -> Extracted:
    import docx

    document = docx.Document(io.BytesIO(data))
    chunks, section, buffer = [], "", []

    def flush():
        if buffer:
            for part in _split("\n\n".join(buffer)):
                chunks.append((None, section, part))
            buffer.clear()

    for para in document.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = (para.style.name or "").lower() if para.style is not None else ""
        if style.startswith("heading") or style.startswith("заголовок") or style == "title":
            flush()
            section = text[:300]
        else:
            buffer.append(text)
    flush()
    for t_index, table in enumerate(document.tables, start=1):
        rows = [" | ".join(c.text.strip() for c in row.cells) for row in table.rows]
        for part in _split("\n".join(rows)):
            chunks.append((None, f"Таблица {t_index}", part))
    if not chunks:
        return Extracted(status="needs_ocr", note="В документе нет текста. Нужен ручной ввод.")
    return Extracted(status="ok", chunks=chunks)


def _extract_xlsx(data: bytes) -> Extracted:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    chunks = []
    for ws in wb.worksheets:
        lines = []
        for row in ws.iter_rows(values_only=True):
            cells = [str(v).strip() for v in row if v is not None and str(v).strip()]
            if cells:
                lines.append(" | ".join(cells))
            if len(lines) > 5000:
                break
        for part in _split("\n\n".join(lines)):
            chunks.append((None, f"Лист «{ws.title}»", part))
    wb.close()
    if not chunks:
        return Extracted(status="needs_ocr", note="Таблица пустая.")
    return Extracted(status="ok", chunks=chunks)


def _extract_txt(data: bytes) -> Extracted:
    text = _decode_text(data)
    chunks, section, buffer = [], "", []

    def flush():
        if buffer:
            for part in _split("\n".join(buffer)):
                chunks.append((None, section, part))
            buffer.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            flush()
            section = stripped.lstrip("#").strip()[:300]
        else:
            buffer.append(line)
    flush()
    if not chunks:
        return Extracted(status="needs_ocr", note="Файл пустой.")
    return Extracted(status="ok", chunks=chunks)
