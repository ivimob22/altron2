"""Документы рабочей папки: PDF, DOCX, XLSX, TXT и Markdown.

Джарвис работает только с файлами внутри рабочей папки (cfg.workspace). Текст документа делится
на фрагменты (~1400 символов с перекрытием) с указанием места («стр. 3», «лист «Итоги»», «раздел …»);
фрагменты лежат в базе с полнотекстовым поиском. Большой файл целиком в модель не отправляется:
она получает нужные фрагменты (поиск по словам и по смыслу) или начало документа в пределах лимита.

Создание и правка: md/txt/docx/pdf/xlsx. Перед правкой — копия в data/doc_backups, удаление — в data/trash.
Пакеты pypdf, python-docx, openpyxl и fpdf2 подключаются лениво: без них остальное работает,
а для недостающего формата выдаётся понятная ошибка.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from . import semantic
from .storage import Store, now_local, search_terms

FORMATS = {".pdf": "PDF", ".docx": "Word", ".xlsx": "Excel", ".txt": "Текст", ".md": "Markdown",
           ".markdown": "Markdown", ".csv": "CSV"}
CREATE_FORMATS = ("md", "txt", "docx", "pdf", "xlsx")
CHUNK = 1400
OVERLAP = 150
MAX_FILE_MB = 80              # больше — не индексируем (сообщаем)
MAX_DOCS = 3000               # сколько файлов смотреть в рабочей папке
MAX_XLSX_ROWS = 20000         # строк на лист при чтении
SEMANTIC_ALL_LIMIT = 4000     # до стольких фрагментов поиск по смыслу идёт по всем, дальше — по найденным словам
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".trash"}
PACKAGES = {".pdf": ("pypdf", "pypdf"), ".docx": ("docx", "python-docx"), ".xlsx": ("openpyxl", "openpyxl")}


class DocError(Exception):
    """Понятная ошибка для хозяина и модели."""


@dataclass
class Extracted:
    parts: list[tuple[str, str]] = field(default_factory=list)   # (место, текст)
    pages: int = 0
    outline: list[str] = field(default_factory=list)              # заголовки, листы


def _need(ext: str) -> Any:
    mod, pip = PACKAGES[ext]
    try:
        return __import__(mod)
    except ImportError:
        raise DocError(f"для файлов {ext} нужен пакет {pip}: pip install {pip}") from None


# ---------- чтение ----------
def decode_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    if b"\x00" in raw[:4096]:
        raise DocError("это не текстовый файл")
    try:
        return raw.decode("cp1251")   # старые файлы из Блокнота Windows
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def _extract_pdf(path: Path) -> Extracted:
    pypdf = _need(".pdf")
    try:
        reader = pypdf.PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocError("PDF защищён паролем — откройте его и сохраните копию без пароля")
        out = Extracted(pages=len(reader.pages))
        for i, page in enumerate(reader.pages, 1):
            try:
                text = page.extract_text() or ""
            except Exception:  # noqa: BLE001 — одна битая страница не должна ронять весь файл
                text = ""
            text = re.sub(r"[ \t]+\n", "\n", text).strip()
            if text:
                out.parts.append((f"стр. {i}", text))
        try:
            out.outline = [str(o.title) for o in reader.outline if hasattr(o, "title")][:60]
        except Exception:  # noqa: BLE001
            pass
    except DocError:
        raise
    except Exception as e:  # noqa: BLE001
        raise DocError(f"не удалось прочитать PDF: {e}") from None
    if out.pages and not out.parts:
        raise DocError("в PDF нет текста (похоже на скан). Покажите страницу Джарвису в разделе «Зрение» — "
                       "он прочитает её с картинки")
    return out


def _is_heading(style: str) -> int:
    m = re.match(r"(?:heading|заголовок)\s*(\d)?", style.strip().lower())
    if m:
        return int(m.group(1) or 1)
    return 1 if style.strip().lower() in ("title", "название") else 0


def _extract_docx(path: Path) -> Extracted:
    docx = _need(".docx")
    try:
        doc = docx.Document(str(path))
    except Exception as e:  # noqa: BLE001
        raise DocError(f"не удалось открыть DOCX: {e}") from None
    out = Extracted()
    section, buf = "начало", []

    def flush() -> None:
        if buf:
            out.parts.append((section, "\n".join(buf)))
            buf.clear()

    body = doc.element.body
    tables = {t._tbl: t for t in doc.tables}
    paragraphs = {p._p: p for p in doc.paragraphs}
    for child in body.iterchildren():
        if child in paragraphs:
            p = paragraphs[child]
            text = p.text.strip()
            if not text:
                continue
            level = _is_heading(p.style.name if p.style is not None else "")
            if level:
                flush()
                section = f"раздел «{text[:60]}»"
                out.outline.append(("  " * (level - 1)) + text)
            buf.append(("#" * level + " " if level else "") + text)
        elif child in tables:
            for row in tables[child].rows:
                cells = []
                for c in row.cells:
                    t = c.text.strip().replace("\n", " ")
                    if not cells or cells[-1] != t:   # объединённые ячейки повторяются — один раз
                        cells.append(t)
                if any(cells):
                    buf.append(" | ".join(cells))
    flush()
    out.pages = 0
    return out


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, dt.datetime):
        return v.strftime("%d.%m.%Y %H:%M") if (v.hour or v.minute) else v.strftime("%d.%m.%Y")
    if isinstance(v, dt.date):
        return v.strftime("%d.%m.%Y")
    return str(v).strip()


def col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _extract_xlsx(path: Path) -> Extracted:
    openpyxl = _need(".xlsx")
    try:
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        # формулы: у файла, сохранённого не Excel (а, например, Джарвисом), посчитанных значений нет —
        # тогда показываем саму формулу
        wbf = openpyxl.load_workbook(str(path), read_only=True, data_only=False)
    except Exception as e:  # noqa: BLE001
        raise DocError(f"не удалось открыть XLSX: {e}") from None
    out = Extracted()
    try:
        for ws, wsf in zip(wb.worksheets, wbf.worksheets):
            out.outline.append(ws.title)
            lines, start, cut = [], 1, False
            header: list[str] = []
            for i, (row, frow) in enumerate(zip(ws.iter_rows(values_only=True), wsf.iter_rows(values_only=True)), 1):
                if i > MAX_XLSX_ROWS:
                    cut = True
                    break
                cells = [_cell(v if v is not None or j >= len(frow) else frow[j]) for j, v in enumerate(row)]
                while cells and not cells[-1]:
                    cells.pop()
                if not cells:
                    continue
                if not header:
                    header = cells
                lines.append(f"{i}: " + " | ".join(cells))
                if sum(len(x) for x in lines) > CHUNK * 3:
                    out.parts.append((f"лист «{ws.title}», строки {start}–{i}", _with_header(header, lines, start)))
                    lines, start = [], i + 1
            if lines:
                out.parts.append((f"лист «{ws.title}», строки {start}–{start + len(lines) - 1}"
                                  if start > 1 else f"лист «{ws.title}»", _with_header(header, lines, start)))
            if cut:
                out.parts.append((f"лист «{ws.title}»", f"(показаны первые {MAX_XLSX_ROWS} строк листа)"))
    finally:
        wb.close()
        wbf.close()
    out.pages = len(out.outline)
    return out


def _with_header(header: list[str], lines: list[str], start: int) -> str:
    if start > 1 and header:
        return "заголовок: " + " | ".join(header) + "\n" + "\n".join(lines)
    return "\n".join(lines)


def _extract_text(path: Path) -> Extracted:
    text = decode_text(path.read_bytes())
    out = Extracted()
    if path.suffix.lower() in (".md", ".markdown"):
        section, buf = "начало", []
        for line in text.splitlines():
            m = re.match(r"(#{1,6})\s+(.+)", line)
            if m:
                if "".join(buf).strip():
                    out.parts.append((section, "\n".join(buf).strip()))
                buf = []
                section = f"раздел «{m.group(2).strip()[:60]}»"
                out.outline.append("  " * (len(m.group(1)) - 1) + m.group(2).strip())
            buf.append(line)
        if "".join(buf).strip():
            out.parts.append((section, "\n".join(buf).strip()))
    elif text.strip():
        out.parts.append(("", text.strip()))
    return out


def extract(path: Path) -> Extracted:
    ext = path.suffix.lower()
    if ext not in FORMATS:
        raise DocError(f"формат {ext or 'без расширения'} не поддерживается: PDF, DOCX, XLSX, TXT, MD, CSV")
    size = path.stat().st_size
    if size > MAX_FILE_MB * 2**20:
        raise DocError(f"файл больше {MAX_FILE_MB} МБ — разделите его на части")
    if ext == ".pdf":
        return _extract_pdf(path)
    if ext == ".docx":
        return _extract_docx(path)
    if ext == ".xlsx":
        return _extract_xlsx(path)
    return _extract_text(path)


def chunk_text(text: str, size: int = CHUNK, overlap: int = OVERLAP) -> list[str]:
    """Разбить текст на куски ~size символов по абзацам и предложениям, с перекрытием overlap."""
    text = text.strip()
    if len(text) <= size:
        return [text] if text else []
    pieces: list[str] = []
    for para in re.split(r"\n\s*\n|\n(?=#)", text):
        para = para.strip()
        if not para:
            continue
        if len(para) <= size:
            pieces.append(para)
            continue
        sentences = re.split(r"(?<=[.!?…])\s+|\n", para)
        for s in sentences:
            while len(s) > size:          # очень длинная «фраза» без точек (таблица, код)
                cut = s.rfind(" ", 0, size)
                cut = cut if cut > size // 2 else size
                pieces.append(s[:cut])
                s = s[cut:].strip()
            if s:
                pieces.append(s)
    chunks: list[str] = []
    cur = ""
    for p in pieces:
        if cur and len(cur) + 1 + len(p) > size:
            chunks.append(cur)
            tail = cur[-overlap:]
            sp = tail.find(" ")
            cur = (tail[sp + 1:] if 0 <= sp < overlap - 20 else tail) + "\n" + p
        else:
            cur = f"{cur}\n{p}" if cur else p
    if cur.strip():
        chunks.append(cur)
    return chunks


def chunks_of(ex: Extracted) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for loc, text in ex.parts:
        for piece in chunk_text(text):
            out.append((loc, piece))
    return out


# ---------- создание ----------
def parse_blocks(content: str) -> list[tuple[str, Any]]:
    """Простая разметка Markdown → блоки: ("h", (уровень, текст)), ("p", текст), ("li", текст),
    ("ol", текст), ("table", [[ячейки]]), ("hr", None)."""
    blocks: list[tuple[str, Any]] = []
    para: list[str] = []
    table: list[list[str]] = []

    def flush() -> None:
        if para:
            blocks.append(("p", " ".join(x.strip() for x in para)))
            para.clear()
        if table:
            blocks.append(("table", [r[:] for r in table]))
            table.clear()

    for line in content.replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if s.startswith("|") and s.endswith("|") and len(s) > 1:
            if para:
                blocks.append(("p", " ".join(para)))
                para.clear()
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue          # строка-разделитель |---|---|
            table.append(cells)
            continue
        if table:
            flush()
        if not s:
            flush()
            continue
        m = re.match(r"(#{1,6})\s+(.*)", s)
        if m:
            flush()
            blocks.append(("h", (len(m.group(1)), m.group(2).strip())))
        elif re.match(r"[-*•]\s+", s):
            flush()
            blocks.append(("li", re.sub(r"^[-*•]\s+", "", s)))
        elif re.match(r"\d+[.)]\s+", s):
            flush()
            blocks.append(("ol", re.sub(r"^\d+[.)]\s+", "", s)))
        elif re.fullmatch(r"[-*_]{3,}", s):
            flush()
            blocks.append(("hr", None))
        else:
            para.append(s)
    flush()
    return blocks


_BOLD = re.compile(r"\*\*(.+?)\*\*")


def _runs(paragraph: Any, text: str) -> None:
    pos = 0
    for m in _BOLD.finditer(text):
        if m.start() > pos:
            paragraph.add_run(text[pos:m.start()])
        paragraph.add_run(m.group(1)).bold = True
        pos = m.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


def write_docx(path: Path, content: str, title: str = "") -> None:
    docx = _need(".docx")
    doc = docx.Document()
    if title:
        doc.add_heading(title, level=0)
    _docx_blocks(doc, content)
    doc.save(str(path))


def _docx_blocks(doc: Any, content: str) -> None:
    for kind, data in parse_blocks(content):
        if kind == "h":
            doc.add_heading(data[1], level=min(data[0], 4))
        elif kind == "li":
            _runs(doc.add_paragraph(style="List Bullet"), data)
        elif kind == "ol":
            _runs(doc.add_paragraph(style="List Number"), data)
        elif kind == "table":
            cols = max(len(r) for r in data)
            t = doc.add_table(rows=0, cols=cols)
            t.style = "Table Grid"
            for i, r in enumerate(data):
                cells = t.add_row().cells
                for j in range(cols):
                    cells[j].text = r[j] if j < len(r) else ""
                    if i == 0:
                        for run in cells[j].paragraphs[0].runs:
                            run.bold = True
        elif kind == "hr":
            doc.add_paragraph("—" * 20)
        else:
            _runs(doc.add_paragraph(), data)


def font_candidates() -> list[tuple[Path, Path | None]]:
    """Шрифты с кириллицей для PDF: (обычный, жирный) — Windows, macOS, Linux."""
    win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    return [
        (win / "arial.ttf", win / "arialbd.ttf"),
        (win / "segoeui.ttf", win / "segoeuib.ttf"),
        (win / "calibri.ttf", win / "calibrib.ttf"),
        (Path("/System/Library/Fonts/Supplemental/Arial.ttf"), Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf")),
        (Path("/Library/Fonts/Arial Unicode.ttf"), None),
        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
        (Path("/usr/share/fonts/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf")),
        (Path("/usr/share/fonts/TTF/DejaVuSans.ttf"), Path("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf")),
        (Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
         Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")),
        (Path("/usr/share/fonts/noto/NotoSans-Regular.ttf"), Path("/usr/share/fonts/noto/NotoSans-Bold.ttf")),
    ]


def find_font() -> tuple[Path, Path | None]:
    for regular, bold in font_candidates():
        if regular.is_file():
            return regular, (bold if bold and bold.is_file() else None)
    raise DocError("не нашёл шрифт с кириллицей для PDF (Arial, Segoe UI или DejaVu Sans). "
                   "Сохраните документ в DOCX — его можно напечатать в PDF из Word")


def write_pdf(path: Path, content: str, title: str = "") -> None:
    try:
        from fpdf import FPDF  # noqa: PLC0415
    except ImportError:
        raise DocError("для PDF нужен пакет fpdf2: pip install fpdf2") from None
    regular, bold = find_font()
    pdf = FPDF(format="A4")
    pdf.set_margins(18, 16, 18)
    pdf.set_auto_page_break(True, margin=16)
    pdf.add_font("Main", "", str(regular))
    pdf.add_font("Main", "B", str(bold or regular))
    pdf.add_page()
    width = pdf.w - pdf.l_margin - pdf.r_margin

    def para(text: str, size: float = 11, style: str = "", indent: str = "", gap: float = 1.6) -> None:
        pdf.set_font("Main", style, size)
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(width, size * 0.5, indent + text, markdown="**" in text, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(gap)

    if title:
        para(title, 18, "B", gap=4)
    n = 0
    for kind, data in parse_blocks(content):
        if kind != "ol":
            n = 0
        if kind == "h":
            para(data[1], {1: 16, 2: 14, 3: 12.5}.get(data[0], 11.5), "B", gap=2.2)
        elif kind == "li":
            para(data, indent="•  ")
        elif kind == "ol":
            n += 1
            para(data, indent=f"{n}.  ")
        elif kind == "table":
            pdf.set_font("Main", "", 9.5)
            cols = max(len(r) for r in data)
            with pdf.table(width=width, line_height=5, first_row_as_headings=True) as t:
                for r in data:
                    row = t.row()
                    for j in range(cols):
                        row.cell(r[j] if j < len(r) else "")
            pdf.ln(2)
        elif kind == "hr":
            y = pdf.get_y() + 1
            pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
            pdf.ln(4)
        else:
            para(data)
    pdf.output(str(path))


def _value(text: str) -> Any:
    s = text.strip()
    if s.startswith("="):
        return s                                   # формула Excel
    if re.fullmatch(r"-?\d{1,15}", s):
        return int(s)
    if re.fullmatch(r"-?\d+[.,]\d+", s):
        return float(s.replace(",", "."))
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s)
    if m:
        try:
            return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return s
    return s


def parse_sheets(content: str) -> list[tuple[str, list[list[str]]]]:
    """Текст таблицы → листы. «## Имя листа» начинает лист; строки — таблица Markdown | a | b |,
    либо значения через табуляцию или «;». Пустая модель листа — «Лист1»."""
    sheets: list[tuple[str, list[list[str]]]] = []
    name, rows = "Лист1", []
    for line in content.replace("\r\n", "\n").split("\n"):
        s = line.strip()
        m = re.match(r"#{1,6}\s+(.+)", s)
        if m:
            if rows:
                sheets.append((name, rows))
            name, rows = m.group(1).strip()[:31], []
            continue
        if not s:
            continue
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue
        elif "\t" in s:
            cells = [c.strip() for c in s.split("\t")]
        elif ";" in s:
            cells = [c.strip() for c in s.split(";")]
        else:
            cells = [s]
        rows.append(cells)
    if rows or not sheets:
        sheets.append((name, rows))
    return sheets


def write_xlsx(path: Path, content: str, title: str = "") -> None:
    openpyxl = _need(".xlsx")
    from openpyxl.styles import Font  # noqa: PLC0415
    from openpyxl.utils import get_column_letter  # noqa: PLC0415

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    used: set[str] = set()
    for name, rows in parse_sheets(content):
        safe = re.sub(r"[\[\]:*?/\\]", " ", name).strip()[:31] or "Лист"
        base, k = safe, 2
        while safe.lower() in used:
            safe = f"{base[:28]} {k}"
            k += 1
        used.add(safe.lower())
        ws = wb.create_sheet(safe)
        for r in rows:
            ws.append([_value(c) for c in r])
        if rows:
            for c in ws[1]:
                c.font = Font(bold=True)
            for j in range(1, max(len(r) for r in rows) + 1):
                width = max((len(r[j - 1]) for r in rows if j - 1 < len(r)), default=8)
                ws.column_dimensions[get_column_letter(j)].width = min(60, max(8, width + 2))
            for row in ws.iter_rows():
                for c in row:
                    if isinstance(c.value, dt.date):
                        c.number_format = "DD.MM.YYYY"
    if title:
        wb.properties.title = title
    wb.save(str(path))


def write_text(path: Path, content: str, title: str = "") -> None:
    body = content
    if title and path.suffix.lower() in (".md", ".markdown") and not content.lstrip().startswith("#"):
        body = f"# {title}\n\n{content}"
    elif title and path.suffix.lower() == ".txt":
        body = f"{title}\n\n{content}"
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(body if body.endswith("\n") else body + "\n")


WRITERS: dict[str, Callable[[Path, str, str], None]] = {
    ".md": write_text, ".txt": write_text, ".docx": write_docx, ".pdf": write_pdf, ".xlsx": write_xlsx}


# ---------- библиотека ----------
class DocLibrary:
    """Документы рабочей папки: список, индекс, поиск, чтение, создание, правка, удаление, история."""

    def __init__(self, cfg: Any, store: Store, request: Callable[..., Any] | None = None):
        self.cfg, self.store = cfg, store
        self.sem = semantic.for_store(cfg, store, request)
        self._lock = threading.RLock()

    @property
    def root(self) -> Path:
        return self.cfg.workspace

    def resolve(self, rel: str) -> Path:
        rel = (rel or "").strip().strip('"').replace("\\", "/")
        if not rel:
            raise DocError("не указан файл")
        p = Path(rel).expanduser()
        target = (p if p.is_absolute() else self.root / p).resolve()
        if not target.is_relative_to(self.root):
            raise DocError("можно работать только с файлами внутри рабочей папки Джарвиса "
                           f"({self.root}). Скопируйте документ туда")
        return target

    def rel(self, path: Path) -> str:
        return path.resolve().relative_to(self.root).as_posix()

    def find(self, name: str) -> Path:
        """Файл по пути или по части имени («отчёт» → Отчёт за май.docx)."""
        try:
            p = self.resolve(name)
            if p.is_file():
                return p
        except DocError:
            if Path(name).is_absolute() or ".." in Path(name.replace("\\", "/")).parts:
                raise
        key = Path(name.replace("\\", "/")).name.lower().replace("ё", "е")
        stem = Path(key).stem
        hits = [d for d in self.scan() if stem and (stem in d["name"].lower().replace("ё", "е")
                                                    or stem in d["path"].lower().replace("ё", "е"))]
        if len(hits) == 1:
            return self.resolve(hits[0]["path"])
        if len(hits) > 1:
            exact = [d for d in hits if d["name"].lower().replace("ё", "е") == key]
            if len(exact) == 1:
                return self.resolve(exact[0]["path"])
            raise DocError("подходит несколько документов: " + ", ".join(d["path"] for d in hits[:8]))
        raise DocError(f"нет такого документа в рабочей папке: {name}")

    # ---------- список ----------
    def _walk(self) -> Iterable[Path]:
        n = 0
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS)
            for f in sorted(filenames):
                if f.startswith((".", "~$")):     # ~$… — временные файлы открытого Word/Excel
                    continue
                p = Path(dirpath) / f
                # ссылка наружу: содержимое не в рабочей папке, работать с ним нельзя
                if p.suffix.lower() in FORMATS and p.resolve().is_relative_to(self.root):
                    yield p
                    n += 1
                    if n >= MAX_DOCS:
                        return

    def scan(self) -> list[dict]:
        """Обновить список документов по рабочей папке (без чтения содержимого). Возвращает список."""
        with self._lock:
            known = {d["path"]: d for d in self.store.rows("SELECT * FROM documents")}
            seen: set[str] = set()
            with self.store.tx() as con:
                for p in self._walk():
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    rel = self.rel(p)
                    seen.add(rel)
                    mtime = dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
                    old = known.get(rel)
                    if old is None:
                        con.execute("INSERT INTO documents(path, name, ext, size, mtime, added) VALUES (?, ?, ?, ?, ?, ?)",
                                    (rel, p.name, p.suffix.lower(), st.st_size, mtime, now_local().isoformat(timespec="seconds")))
                    elif old["mtime"] != mtime or old["size"] != st.st_size:
                        con.execute("UPDATE documents SET size = ?, mtime = ?, status = CASE WHEN status = 'ready' "
                                    "THEN 'changed' ELSE status END WHERE id = ?", (st.st_size, mtime, old["id"]))
                for rel, d in known.items():
                    if rel not in seen:
                        self._forget(con, d["id"])
            return self.list_docs(limit=MAX_DOCS)

    def _forget(self, con: Any, doc_id: int) -> None:
        con.execute("DELETE FROM vectors WHERE kind = 'chunk' AND ref IN (SELECT id FROM doc_chunks WHERE doc_id = ?)",
                    (doc_id,))
        con.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (doc_id,))
        con.execute("DELETE FROM documents WHERE id = ?", (doc_id,))

    def list_docs(self, query: str = "", ext: str = "", limit: int = 500) -> list[dict]:
        sql, args = "SELECT * FROM documents", []
        where = []
        if ext:
            where.append("ext = ?")
            args.append(ext if ext.startswith(".") else "." + ext)
        if where:
            sql += " WHERE " + " AND ".join(where)
        docs = self.store.rows(sql + " ORDER BY mtime DESC", tuple(args))
        key = query.strip().lower().replace("ё", "е")
        if key:  # не в SQL: lower() и LIKE в SQLite не знают кириллицы
            docs = [d for d in docs if key in d["path"].lower().replace("ё", "е")]
        docs = docs[:limit]
        for d in docs:
            d["format"] = FORMATS.get(d["ext"], d["ext"])
            d["outline"] = _json_list(d["outline"])
        return docs

    def doc_row(self, path: Path) -> dict | None:
        return self.store.row("SELECT * FROM documents WHERE path = ?", (self.rel(path),))

    # ---------- индекс ----------
    def index(self, path: Path, force: bool = False) -> dict:
        """Прочитать файл и обновить его фрагменты в базе (если файл менялся). Возвращает запись документа."""
        with self._lock:
            if not path.is_file():
                raise DocError(f"нет такого файла: {self.rel(path)}")
            st = path.stat()
            mtime = dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
            rel = self.rel(path)
            row = self.store.row("SELECT * FROM documents WHERE path = ?", (rel,))
            if row and not force and row["indexed_mtime"] == mtime and row["size"] == st.st_size and row["status"] in ("ready", "error"):
                if row["status"] == "error":
                    raise DocError(row["error"])
                return row
            if row is None:
                with self.store.tx() as con:
                    con.execute("INSERT INTO documents(path, name, ext, size, mtime, added) VALUES (?, ?, ?, ?, ?, ?)",
                                (rel, path.name, path.suffix.lower(), st.st_size, mtime, now_local().isoformat(timespec="seconds")))
                row = self.store.row("SELECT * FROM documents WHERE path = ?", (rel,))
            try:
                ex = extract(path)
            except DocError as e:
                with self.store.tx() as con:
                    con.execute("UPDATE documents SET status = 'error', error = ?, indexed_mtime = ?, size = ?, mtime = ? "
                                "WHERE id = ?", (str(e), mtime, st.st_size, mtime, row["id"]))
                raise
            parts = chunks_of(ex)
            with self.store.tx() as con:
                con.execute("DELETE FROM vectors WHERE kind = 'chunk' AND ref IN "
                            "(SELECT id FROM doc_chunks WHERE doc_id = ?)", (row["id"],))
                con.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (row["id"],))
                con.executemany("INSERT INTO doc_chunks(doc_id, n, loc, text) VALUES (?, ?, ?, ?)",
                                [(row["id"], n, loc, text) for n, (loc, text) in enumerate(parts, 1)])
                con.execute("UPDATE documents SET status = 'ready', error = '', indexed_mtime = ?, mtime = ?, size = ?, "
                            "chars = ?, parts = ?, pages = ?, outline = ? WHERE id = ?",
                            (mtime, mtime, st.st_size, sum(len(t) for _, t in ex.parts), len(parts), ex.pages,
                             json.dumps(ex.outline[:200], ensure_ascii=False), row["id"]))
            return self.store.row("SELECT * FROM documents WHERE id = ?", (row["id"],))

    def index_all(self, limit: int = MAX_DOCS) -> dict:
        """Проиндексировать новые и изменённые документы. Ошибочные пропускаются (ошибка запоминается)."""
        done = errors = 0
        for d in self.scan()[:limit]:
            if d["status"] == "ready" and d["indexed_mtime"] == d["mtime"]:
                continue
            try:
                self.index(self.resolve(d["path"]))
                done += 1
            except DocError:
                errors += 1
        return {"indexed": done, "errors": errors}

    def chunks(self, doc_id: int) -> list[dict]:
        return self.store.rows("SELECT id, n, loc, text FROM doc_chunks WHERE doc_id = ? ORDER BY n", (doc_id,))

    # ---------- поиск ----------
    def search(self, query: str, paths: list[str] | None = None, limit: int = 8) -> list[dict]:
        """Лучшие фрагменты по словам и по смыслу. paths — искать только в этих файлах."""
        if not query.strip():
            return []
        doc_ids: list[int] | None = None
        if paths:
            doc_ids = [self.index(self.find(p))["id"] for p in paths]
        else:
            self.index_all()
        boost: dict[int, float] = {}
        fts_hits = self._fts(query, doc_ids, 80)
        for n, cid in enumerate(fts_hits):
            boost[cid] = max(0.1, 0.35 - n * 0.01)
        if doc_ids is not None:
            marks = ",".join("?" * len(doc_ids))
            count = self.store.row(f"SELECT count(*) AS c FROM doc_chunks WHERE doc_id IN ({marks})", doc_ids)["c"]
        else:
            count = self.store.row("SELECT count(*) AS c FROM doc_chunks")["c"]
        if count <= SEMANTIC_ALL_LIMIT:
            if doc_ids is not None:
                rows = self.store.rows(f"SELECT id, text FROM doc_chunks WHERE doc_id IN ({marks})", doc_ids)
            else:
                rows = self.store.rows("SELECT id, text FROM doc_chunks")
        else:
            marks2 = ",".join("?" * len(fts_hits)) or "NULL"
            rows = self.store.rows(f"SELECT id, text FROM doc_chunks WHERE id IN ({marks2})", fts_hits)
        ranked = self.sem.rank(query, [(r["id"], r["text"]) for r in rows], "chunk", boost, min_score=0.1)[:limit]
        if not ranked:
            return []
        marks3 = ",".join("?" * len(ranked))
        info = {r["id"]: r for r in self.store.rows(
            f"SELECT c.id, c.n, c.loc, c.text, d.path, d.name, d.parts FROM doc_chunks c JOIN documents d ON d.id = c.doc_id "
            f"WHERE c.id IN ({marks3})", [cid for cid, _ in ranked])}
        return [{**info[cid], "score": score} for cid, score in ranked if cid in info]

    def _fts(self, query: str, doc_ids: list[int] | None, limit: int) -> list[int]:
        terms = search_terms(query)
        if not terms:
            return []
        extra, args = "", []
        if doc_ids is not None:
            extra = f" AND c.doc_id IN ({','.join('?' * len(doc_ids))})"
            args = list(doc_ids)
        if self.store.has_doc_fts:
            match = " OR ".join(f'"{t}"*' for t in terms)
            try:
                return [r["id"] for r in self.store.rows(
                    "SELECT c.id FROM doc_chunks_fts f JOIN doc_chunks c ON c.id = f.rowid "
                    f"WHERE doc_chunks_fts MATCH ?{extra} ORDER BY bm25(doc_chunks_fts) LIMIT ?", [match, *args, limit])]
            except Exception:  # noqa: BLE001 — странный запрос для FTS — ищем по LIKE
                pass
        like = " OR ".join("lower(c.text) LIKE ?" for _ in terms)
        return [r["id"] for r in self.store.rows(
            f"SELECT c.id FROM doc_chunks c WHERE ({like}){extra} LIMIT ?", [*(f"%{t}%" for t in terms), *args, limit])]

    # ---------- чтение ----------
    def read(self, name: str, *, part: int = 0, query: str = "", mode: str = "", max_chars: int = 8000) -> str:
        """Текст документа для модели в пределах max_chars.
        query — нужные места; part — с этой части; mode="overview" — начало каждого раздела (для пересказа)."""
        path = self.find(name)
        doc = self.index(path)
        chunks = self.chunks(doc["id"])
        self._touch(doc["id"])
        head = (f"Документ: {doc['path']} ({FORMATS.get(doc['ext'], doc['ext'])}, "
                + (f"{doc['pages']} стр., " if doc["ext"] == ".pdf" and doc["pages"] else "")
                + (f"листы: {', '.join(_json_list(doc['outline']))}, " if doc["ext"] == ".xlsx" else "")
                + f"{doc['chars']} символов, частей: {len(chunks)})")
        if not chunks:
            return head + "\nДокумент пустой."
        budget = max(1000, min(int(max_chars), 30000))
        if query.strip():
            hits = self.search(query, [doc["path"]], limit=12)
            picked, used = [], 0
            for h in sorted(hits, key=lambda h: h["n"]):
                if used + len(h["text"]) > budget:
                    break
                picked.append(h)
                used += len(h["text"])
            if not picked:
                return head + f"\nПо запросу «{query}» в документе ничего не нашлось. Прочитай его по частям (part)."
            body = "\n\n".join(f"[часть {h['n']}{', ' + h['loc'] if h['loc'] else ''}]\n{h['text']}" for h in picked)
            return f"{head}\nНайденные места по запросу «{query}»:\n\n{body}"
        if mode == "overview" and len(chunks) > 3:
            per = max(300, budget // min(len(chunks), 24))
            step = max(1, len(chunks) // 24)
            sample = chunks[::step][:24]
            outline = _json_list(doc["outline"])
            body = "\n\n".join(f"[часть {c['n']}{', ' + c['loc'] if c['loc'] else ''}]\n{c['text'][:per]}"
                               + ("…" if len(c["text"]) > per else "") for c in sample)
            return (head + ("\nОглавление: " + "; ".join(x.strip() for x in outline[:40]) if outline else "")
                    + f"\nОбзор: начало каждой {step}-й части (для пересказа; подробности — part или query):\n\n{body}")
        start = max(1, int(part or 1))
        picked, used = [], 0
        for c in chunks[start - 1:]:
            if picked and used + len(c["text"]) > budget:
                break
            picked.append(c)
            used += len(c["text"])
        if not picked:
            return head + f"\nВ документе всего {len(chunks)} частей."
        last = picked[-1]["n"]
        body = "\n\n".join(f"[часть {c['n']}{', ' + c['loc'] if c['loc'] else ''}]\n{c['text']}" for c in picked)
        tail = (f"\n\n[показаны части {start}–{last} из {len(chunks)}; продолжение: part={last + 1}]"
                if last < len(chunks) else "")
        return f"{head}\n\n{body}{tail}"

    def preview(self, name: str, max_chars: int = 20000) -> dict:
        """Для окна «Документы»: сведения о файле и его текст (начало)."""
        path = self.find(name)
        doc = self.index(path)
        self._touch(doc["id"])
        text, used = [], 0
        for c in self.chunks(doc["id"]):
            if used > max_chars:
                break
            text.append({"n": c["n"], "loc": c["loc"], "text": c["text"]})
            used += len(c["text"])
        doc = dict(doc)
        doc["outline"] = _json_list(doc["outline"])
        doc["format"] = FORMATS.get(doc["ext"], doc["ext"])
        return {"doc": doc, "parts": text, "truncated": used > max_chars}

    def _touch(self, doc_id: int) -> None:
        with self.store.tx() as con:
            con.execute("UPDATE documents SET opened = ? WHERE id = ?", (now_local().isoformat(timespec="seconds"), doc_id))

    # ---------- создание и правка ----------
    def target_for(self, name: str, fmt: str = "") -> Path:
        name = (name or "").strip()
        if not name:
            raise DocError("нужно имя файла")
        fmt = (fmt or "").lower().lstrip(".")
        p = Path(name.replace("\\", "/"))
        if fmt and p.suffix.lower().lstrip(".") != fmt:
            p = p.with_name(p.name + "." + fmt) if p.suffix.lower().lstrip(".") not in CREATE_FORMATS else p.with_suffix("." + fmt)
        if not p.suffix:
            p = p.with_suffix(".md")
        if p.suffix.lower() not in WRITERS:
            raise DocError(f"создать можно {', '.join(CREATE_FORMATS)}; {p.suffix} — нет")
        bad = re.search(r'[<>:"|?*\x00-\x1f]', p.name)
        if bad:
            raise DocError(f"недопустимый символ в имени файла: {bad.group()!r}")
        return self.resolve(p.as_posix())

    def create(self, name: str, content: str, *, fmt: str = "", title: str = "", overwrite: bool = False,
               source: str = "") -> dict:
        target = self.target_for(name, fmt)
        if target.exists() and not overwrite:
            raise DocError(f"файл {self.rel(target)} уже есть — выберите другое имя или разрешите перезапись")
        if target.exists():
            self.backup(target)
        if len(content) > 2_000_000:
            raise DocError("слишком большой текст (больше 2 млн символов)")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".tmp-{target.name}")  # с тем же расширением: по нему выбирается вид заголовка
        try:
            WRITERS[target.suffix.lower()](tmp, content, title)
            os.replace(tmp, target)
        except DocError:
            raise
        except PermissionError:
            raise DocError(f"файл {self.rel(target)} занят — закройте его в Word или Excel") from None
        except Exception as e:  # noqa: BLE001
            raise DocError(f"не удалось сохранить {target.name}: {e}") from None
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        doc = self.index(target, force=True)
        self.log(self.rel(target), "create" if not overwrite else "rewrite", f"{len(content)} символов", source)
        return doc

    def backup(self, path: Path) -> Path:
        """Копия файла в data/doc_backups; хранятся 10 последних копий каждого имени."""
        folder = self.cfg.data_dir / "doc_backups"
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"{now_local():%Y%m%d-%H%M%S}-{path.name}"
        n = 1
        while dest.exists():
            n += 1
            dest = folder / f"{now_local():%Y%m%d-%H%M%S}-{n}-{path.name}"
        shutil.copy2(path, dest)
        mine = re.compile(r"\d{8}-\d{6}-(?:\d+-)?" + re.escape(path.name))  # «май-отчёт» — не копия «отчёт»
        # mtime копии — от самого файла, поэтому порядок — по времени в имени
        backups = sorted((p for p in folder.iterdir() if mine.fullmatch(p.name)),
                         key=lambda p: (p.name[:15], p.stat().st_ctime_ns, len(p.name), p.name))
        for extra in backups[:-10]:
            extra.unlink(missing_ok=True)
        return dest

    def edit(self, name: str, action: str, *, text: str = "", find: str = "", replace: str = "",
             sheet: str = "", cells: str = "", source: str = "") -> str:
        """Правка документа. action: append (дописать), replace (заменить find на replace),
        rewrite (заменить всё содержимое), set_cells (Excel: «A1=Итого; B2=42»)."""
        path = self.find(name)
        ext = path.suffix.lower()
        if action not in ("append", "replace", "rewrite", "set_cells"):
            raise DocError("action: append, replace, rewrite или set_cells")
        if ext == ".pdf":
            raise DocError("PDF не правится на месте. Могу создать новый PDF с исправленным текстом "
                           "(create_document) или сохранить правку в DOCX")
        if action == "set_cells" and ext != ".xlsx":
            raise DocError("set_cells — только для таблиц Excel (.xlsx)")
        backup = self.backup(path)
        try:
            if ext in (".txt", ".md", ".markdown", ".csv"):
                detail = self._edit_text(path, action, text, find, replace)
            elif ext == ".docx":
                detail = self._edit_docx(path, action, text, find, replace)
            elif ext == ".xlsx":
                detail = self._edit_xlsx(path, action, text, find, replace, sheet, cells)
            else:
                raise DocError(f"формат {ext} не правится")
        except PermissionError:
            raise DocError(f"файл {self.rel(path)} занят — закройте его в Word или Excel") from None
        self.index(path, force=True)
        self.log(self.rel(path), action, detail, source)
        return f"{detail}. Копия до правки: data/doc_backups/{backup.name}"

    def _edit_text(self, path: Path, action: str, text: str, find: str, replace: str) -> str:
        old = decode_text(path.read_bytes())
        if action == "append":
            new = old.rstrip("\n") + "\n\n" + text.strip("\n") + "\n"
        elif action == "rewrite":
            new = text if text.endswith("\n") else text + "\n"
        else:
            if not find:
                raise DocError("для replace нужен find — что заменить")
            count = old.count(find)
            if not count:
                raise DocError(f"в документе нет текста «{find[:80]}»")
            new = old.replace(find, replace)
            with path.open("w", encoding="utf-8", newline="") as f:
                f.write(new)
            return f"Заменил {count} раз(а)"
        with path.open("w", encoding="utf-8", newline="") as f:
            f.write(new)
        return "Дописал текст" if action == "append" else "Заменил содержимое"

    def _edit_docx(self, path: Path, action: str, text: str, find: str, replace: str) -> str:
        docx = _need(".docx")
        if action == "rewrite":
            write_docx(path, text)
            return "Заменил содержимое"
        doc = docx.Document(str(path))
        if action == "append":
            _docx_blocks(doc, text)
            doc.save(str(path))
            return "Дописал текст"
        if not find:
            raise DocError("для replace нужен find — что заменить")
        count = 0
        paras = list(doc.paragraphs)
        for t in doc.tables:
            cells = {c._tc: c for row in t.rows for c in row.cells}  # объединённая ячейка встречается несколько раз
            for c in cells.values():
                paras += c.paragraphs
        for p in paras:
            if find not in p.text:
                continue
            hit = False
            for run in p.runs:                     # замена внутри одного фрагмента — сохраняет оформление
                if find in run.text:
                    count += run.text.count(find)
                    run.text = run.text.replace(find, replace)
                    hit = True
            if not hit and find in p.text:         # текст разбит на фрагменты — собрать в первый
                count += p.text.count(find)
                full = p.text.replace(find, replace)
                for i, run in enumerate(p.runs):
                    run.text = full if i == 0 else ""
        if not count:
            raise DocError(f"в документе нет текста «{find[:80]}»")
        doc.save(str(path))
        return f"Заменил {count} раз(а)"

    def _edit_xlsx(self, path: Path, action: str, text: str, find: str, replace: str, sheet: str, cells: str) -> str:
        openpyxl = _need(".xlsx")
        wb = openpyxl.load_workbook(str(path))
        try:
            if sheet and sheet not in wb.sheetnames:
                if action in ("append", "set_cells", "rewrite"):
                    ws = wb.create_sheet(sheet[:31])
                else:
                    raise DocError(f"нет листа «{sheet}». Листы: {', '.join(wb.sheetnames)}")
            else:
                ws = wb[sheet] if sheet else wb.active
            if action == "set_cells":
                n = 0
                for item in re.split(r"[;\n]+", cells or text):
                    if not item.strip():
                        continue
                    m = re.fullmatch(r"\s*([A-Za-z]{1,3}[1-9]\d{0,6})\s*=\s*(.*)", item, re.S)
                    if not m:
                        raise DocError(f"не понял «{item.strip()}»: нужно вида A1=значение")
                    ws[m.group(1).upper()] = _value(m.group(2))
                    n += 1
                if not n:
                    raise DocError("cells: что записать, например «A1=Итого; B1=42»")
                detail = f"Записал {n} ячеек на листе «{ws.title}»"
            elif action == "append":
                rows = parse_sheets(text)[0][1] if text.strip() else []
                if not rows:
                    raise DocError("text: строки для добавления (через | , табуляцию или ;)")
                for r in rows:
                    ws.append([_value(c) for c in r])
                detail = f"Добавил {len(rows)} строк на лист «{ws.title}»"
            elif action == "rewrite":
                ws.delete_rows(1, ws.max_row)
                rows = parse_sheets(text)[0][1]
                for r in rows:
                    ws.append([_value(c) for c in r])
                detail = f"Заменил содержимое листа «{ws.title}» ({len(rows)} строк)"
            else:
                if not find:
                    raise DocError("для replace нужен find — что заменить")
                n = 0
                for row in ws.iter_rows():
                    for c in row:
                        if isinstance(c.value, str) and find in c.value:
                            c.value = _value(c.value.replace(find, replace)) if c.value == find else c.value.replace(find, replace)
                            n += 1
                if not n:
                    raise DocError(f"на листе «{ws.title}» нет «{find[:80]}»")
                detail = f"Заменил в {n} ячейках"
            wb.save(str(path))
        finally:
            wb.close()
        return detail

    def delete(self, name: str, source: str = "web") -> str:
        """Убрать документ в корзину Джарвиса (data/trash) — не стирается насовсем.
        Только по точному пути: похожее имя (find) здесь опасно — в корзину ушёл бы чужой документ."""
        path = self.resolve(name)
        if not path.is_file():
            raise DocError(f"нет такого документа в рабочей папке: {name}")
        rel = self.rel(path)
        trash = self.cfg.data_dir / "trash"
        trash.mkdir(parents=True, exist_ok=True)
        dest = trash / f"{now_local():%Y%m%d-%H%M%S}-{path.name}"
        n = 1
        while dest.exists():
            n += 1
            dest = trash / f"{now_local():%Y%m%d-%H%M%S}-{n}-{path.name}"
        try:
            shutil.move(str(path), str(dest))
        except PermissionError:
            raise DocError(f"файл {rel} занят — закройте его в другой программе") from None
        row = self.store.row("SELECT id FROM documents WHERE path = ?", (rel,))
        if row:
            with self.store.tx() as con:
                self._forget(con, row["id"])
        self.log(rel, "delete", f"в корзину: data/trash/{dest.name}", source)
        return f"data/trash/{dest.name}"

    # ---------- история ----------
    def log(self, path: str, action: str, detail: str = "", source: str = "") -> None:
        with self.store.tx() as con:
            con.execute("INSERT INTO doc_history(ts, path, action, detail, source) VALUES (?, ?, ?, ?, ?)",
                        (now_local().isoformat(timespec="seconds"), path, action, detail[:500], source[:60]))
            con.execute("DELETE FROM doc_history WHERE id NOT IN (SELECT id FROM doc_history ORDER BY id DESC LIMIT 1000)")

    def history(self, limit: int = 100, path: str = "") -> list[dict]:
        if path:
            return self.store.rows("SELECT * FROM doc_history WHERE path = ? ORDER BY id DESC LIMIT ?", (path, limit))
        return self.store.rows("SELECT * FROM doc_history ORDER BY id DESC LIMIT ?", (limit,))

    def recent(self, limit: int = 6) -> list[dict]:
        """Недавние документы для главной: открытые, созданные или изменённые."""
        rows = self.store.rows("SELECT path, name, ext, mtime, opened, size FROM documents "
                               "ORDER BY max(opened, mtime) DESC LIMIT ?", (limit,))
        for r in rows:
            r["format"] = FORMATS.get(r["ext"], r["ext"])
        return rows


def _json_list(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    try:
        v = json.loads(raw or "[]")
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def available() -> dict[str, bool]:
    """Какие форматы можно читать и писать на этом компьютере (пакеты установлены)."""
    out = {}
    for ext, (mod, _pip) in PACKAGES.items():
        try:
            __import__(mod)
            out[ext] = True
        except ImportError:
            out[ext] = False
    try:
        import fpdf  # noqa: F401, PLC0415
        out["pdf_write"] = True
    except ImportError:
        out["pdf_write"] = False
    return out


_libs: dict[int, DocLibrary] = {}


def library(cfg: Any, store: Store, request: Callable[..., Any] | None = None) -> DocLibrary:
    lib = _libs.get(id(store))
    if lib is None or lib.store is not store or lib.cfg is not cfg:
        lib = DocLibrary(cfg, store, request)
        _libs[id(store)] = lib
    return lib
