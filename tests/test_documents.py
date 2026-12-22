"""Документы рабочей папки: чтение PDF, DOCX, XLSX, TXT и MD, поиск, большие файлы, создание и правка."""
from __future__ import annotations

import pytest

from altron import documents as D

pytest.importorskip("pypdf")
pytest.importorskip("docx")
pytest.importorskip("openpyxl")

REPORT = """# Отчёт за май

Проект ALTRON идёт по плану. **Важно**: релиз назначен на 20 июня.

## Бюджет

| Статья | Сумма |
|---|---|
| Серверы | 1200 |
| Зарплаты | 5000 |

- первый пункт
- второй пункт
"""


@pytest.fixture
def lib(cfg, store):
    return D.DocLibrary(cfg, store)


def test_create_and_read_every_format(lib):
    for fmt in ("md", "txt", "docx", "pdf"):
        doc = lib.create(f"Отчёты/май.{fmt}", REPORT, title="Май")
        assert doc["status"] == "ready" and doc["parts"] >= 1, fmt
        text = lib.read(f"Отчёты/май.{fmt}")
        assert "релиз назначен на 20 июня" in text, fmt
        assert "Серверы" in text and "1200" in text, fmt
    pdf = lib.read("Отчёты/май.pdf")
    assert "стр. 1" in pdf and "PDF" in pdf
    docx = D.extract(lib.resolve("Отчёты/май.docx"))
    assert any("Бюджет" in o for o in docx.outline)            # заголовки Word → оглавление
    assert any("Серверы | 1200" in t for _, t in docx.parts)   # таблица Word → строки «ячейка | ячейка»


def test_excel_sheets_numbers_dates_and_formulas(lib):
    lib.create("продажи", "## Продажи\nМесяц;Сумма;Дата\nЯнварь;100;01.01.2026\nФевраль;200,5;01.02.2026\n"
                          "## Итог\n| Всего | =SUM(Продажи!B2:B3) |", fmt="xlsx")
    import openpyxl
    wb = openpyxl.load_workbook(lib.resolve("продажи.xlsx"))
    assert wb.sheetnames == ["Продажи", "Итог"]
    ws = wb["Продажи"]
    assert ws["B2"].value == 100 and ws["B3"].value == 200.5          # числа — числами
    assert ws["C2"].value.year == 2026                                   # даты — датами
    assert wb["Итог"]["B1"].value == "=SUM(Продажи!B2:B3)"               # формула осталась формулой
    text = lib.read("продажи.xlsx")
    assert "лист «Продажи»" in text and "Январь | 100 | 01.01.2026" in text
    assert "=SUM(Продажи!B2:B3)" in text                                 # без посчитанного значения видна формула
    out = lib.edit("продажи.xlsx", "set_cells", cells="D1=Примечание; D2=ок", sheet="Продажи")
    assert "2 ячеек" in out
    assert openpyxl.load_workbook(lib.resolve("продажи.xlsx"))["Продажи"]["D2"].value == "ок"
    lib.edit("продажи.xlsx", "append", text="Март;300;01.03.2026", sheet="Продажи")
    assert "Март | 300" in lib.read("продажи.xlsx")


def test_text_encodings_and_markdown_sections(lib, cfg):
    (cfg.workspace / "старый.txt").write_bytes("Привет из Блокнота".encode("cp1251"))
    assert "Привет из Блокнота" in lib.read("старый.txt")
    (cfg.workspace / "заметки.md").write_text("# Раз\nтекст один\n# Два\nтекст два", encoding="utf-8")
    ex = D.extract(cfg.workspace / "заметки.md")
    assert [loc for loc, _ in ex.parts] == ["раздел «Раз»", "раздел «Два»"]


def test_search_finds_relevant_part_across_documents(lib, cfg):
    lib.create("май.docx", REPORT)
    (cfg.workspace / "рецепт.txt").write_text("Борщ: свёкла, капуста, картофель, морковь.", encoding="utf-8")
    hits = lib.search("сколько стоят серверы")
    assert hits and hits[0]["path"] == "май.docx" and "Серверы" in hits[0]["text"]
    assert lib.search("капусту для борща")[0]["path"] == "рецепт.txt"     # формы слов
    only = lib.search("серверы", ["рецепт.txt"])
    assert all(h["path"] == "рецепт.txt" for h in only)


def test_big_file_is_chunked_and_read_in_parts(lib, cfg):
    body = "\n\n".join(f"Глава {i}. " + "Обычный текст без особых слов. " * 40 for i in range(120))
    body += "\n\nСекретный пароль от сейфа — 4242. Код ракеты — синий."
    (cfg.workspace / "книга.txt").write_text(body, encoding="utf-8")
    doc = lib.index(cfg.workspace / "книга.txt")
    assert doc["parts"] > 100
    chunks = lib.chunks(doc["id"])
    assert max(len(c["text"]) for c in chunks) <= D.CHUNK + D.OVERLAP + 50
    first = lib.read("книга.txt", max_chars=3000)
    assert len(first) < 4500 and "продолжение: part=" in first        # лимит контекста соблюдён
    nxt = int(first.rsplit("part=", 1)[1].rstrip("]"))
    assert f"[часть {nxt}" in lib.read("книга.txt", part=nxt, max_chars=3000)
    found = lib.read("книга.txt", query="код ракеты")
    assert "синий" in found and len(found) < 9000                      # только нужные места
    overview = lib.read("книга.txt", mode="overview", max_chars=4000)
    assert "Обзор" in overview and len(overview) < 9000


def test_edit_docx_keeps_backup_and_history(lib, cfg):
    lib.create("план.docx", REPORT)
    out = lib.edit("план.docx", "replace", find="20 июня", replace="1 июля")
    assert "Заменил 1" in out and "doc_backups" in out
    assert "1 июля" in lib.read("план.docx") and "20 июня" not in lib.read("план.docx")
    assert list((cfg.data_dir / "doc_backups").glob("*план.docx"))
    lib.edit("план.docx", "append", text="## Итоги\nВсё хорошо.")
    assert "Всё хорошо" in lib.read("план.docx")
    with pytest.raises(D.DocError, match="нет текста"):
        lib.edit("план.docx", "replace", find="такого нет", replace="x")
    actions = [h["action"] for h in lib.history()]
    assert actions[:3] == ["append", "replace", "create"]


def test_pdf_cannot_be_edited_in_place(lib):
    lib.create("акт.pdf", "Текст")
    with pytest.raises(D.DocError, match="PDF не правится"):
        lib.edit("акт.pdf", "append", text="ещё")


def test_paths_stay_inside_workspace(lib, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("тайна", encoding="utf-8")
    for bad in ("../secret.txt", str(secret)):
        with pytest.raises(D.DocError, match="рабочей папки"):
            lib.read(bad)
    with pytest.raises(D.DocError):
        lib.create("../вне.md", "x")
    with pytest.raises(D.DocError, match="уже есть"):
        lib.create("a.md", "1")
        lib.create("a.md", "2")


def test_delete_moves_to_trash_and_scan_forgets(lib, cfg):
    lib.create("старое.md", "удалить меня")
    lib.scan()
    where = lib.delete("старое.md")
    assert where.startswith("data/trash/") and not (cfg.workspace / "старое.md").exists()
    assert list((cfg.data_dir / "trash").glob("*старое.md"))
    assert not [d for d in lib.scan() if d["path"] == "старое.md"]
    assert not lib.search("удалить меня")


def test_broken_and_scanned_files_give_clear_errors(lib, cfg):
    (cfg.workspace / "битый.pdf").write_bytes(b"%PDF-1.4 not really")
    with pytest.raises(D.DocError, match="PDF"):
        lib.read("битый.pdf")
    assert [d for d in lib.scan() if d["path"] == "битый.pdf"][0]["status"] == "error"
    (cfg.workspace / "x.docx").write_bytes(b"not a zip")
    with pytest.raises(D.DocError, match="DOCX"):
        lib.read("x.docx")


def test_find_by_part_of_name(lib):
    lib.create("Договор аренды.docx", "Арендатор платит 1 числа.")
    assert lib.rel(lib.find("договор")) == "Договор аренды.docx"
    lib.create("Договор поставки.docx", "Поставка в среду.")
    with pytest.raises(D.DocError, match="несколько"):
        lib.find("договор")


def test_parse_blocks_markdown():
    blocks = D.parse_blocks("# Заголовок\nабзац\nпродолжение\n\n- пункт\n1. раз\n| a | b |\n|---|---|\n| 1 | 2 |\n---")
    kinds = [k for k, _ in blocks]
    assert kinds == ["h", "p", "li", "ol", "table", "hr"]
    assert blocks[1][1] == "абзац продолжение"
    assert blocks[4][1] == [["a", "b"], ["1", "2"]]


def test_chunk_text_overlaps_and_limits():
    text = " ".join(f"Предложение номер {i}." for i in range(400))
    chunks = D.chunk_text(text, size=500, overlap=80)
    assert len(chunks) > 10 and all(len(c) <= 600 for c in chunks)
    assert chunks[1][:20] in chunks[0] or chunks[0][-30:].split()[-1] in chunks[1]   # перекрытие


# ---------- найдено при проверке проекта ----------
def test_delete_never_takes_a_similar_document(lib):
    """Файл уже убран (второй щелчок по «Удалить») — похожий документ в корзину не уходит."""
    lib.create("отчёт.md", "первый")
    lib.create("годовой отчёт.md", "второй")
    lib.delete("отчёт.md")
    with pytest.raises(D.DocError):
        lib.delete("отчёт.md")
    assert lib.resolve("годовой отчёт.md").is_file()


def test_trash_keeps_both_files_with_one_name(lib, cfg):
    lib.create("а/план.txt", "один")
    lib.create("б/план.txt", "два")
    lib.delete("а/план.txt")
    lib.delete("б/план.txt")
    assert len(list((cfg.data_dir / "trash").iterdir())) == 2


def test_backups_of_other_documents_are_not_pruned(lib, cfg):
    lib.create("май-отчёт.txt", "майский")
    lib.edit("май-отчёт.txt", "append", text="ещё")
    lib.create("отчёт.txt", "общий")
    for i in range(12):
        lib.edit("отчёт.txt", "append", text=str(i))
    names = [p.name for p in (cfg.data_dir / "doc_backups").iterdir()]
    assert sum(n.endswith("май-отчёт.txt") for n in names) == 1
    assert sum(n.endswith("-отчёт.txt") and "май" not in n for n in names) == 10
    lib.create("смета [2026].txt", "1")                            # скобки в имени — не шаблон поиска
    for i in range(12):
        lib.edit("смета [2026].txt", "append", text=str(i))
    assert sum("смета" in p.name for p in (cfg.data_dir / "doc_backups").iterdir()) == 10


def test_title_is_kept_in_text_formats(lib):
    lib.create("заметка.md", "текст", title="Планы")
    lib.create("заметка2.txt", "текст", title="Планы")
    assert lib.resolve("заметка.md").read_text(encoding="utf-8").startswith("# Планы")
    assert lib.resolve("заметка2.txt").read_text(encoding="utf-8").startswith("Планы\n")


def test_list_filter_ignores_case_and_yo(lib):
    lib.create("Отчёт за май.md", "x")
    for q in ("отчёт", "ОТЧЕТ", "Отчёт"):
        assert [d["name"] for d in lib.list_docs(q)] == ["Отчёт за май.md"], q


def test_find_sees_more_than_500_documents(lib, cfg):
    import os
    cfg.workspace.mkdir(parents=True, exist_ok=True)
    for i in range(510):
        (cfg.workspace / f"f{i:04}.txt").write_text("x", encoding="utf-8")
    old = cfg.workspace / "договор.txt"
    old.write_text("старый", encoding="utf-8")
    os.utime(old, (1_000_000_000, 1_000_000_000))
    assert lib.find("договор").name == "договор.txt"


def test_link_outside_workspace_does_not_break_the_list(lib, cfg, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("чужое", encoding="utf-8")
    lib.create("свой.txt", "x")
    try:
        (cfg.workspace / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("ссылки недоступны")
    assert [d["name"] for d in lib.scan()] == ["свой.txt"]


def test_docx_replace_counts_merged_cells_once(lib):
    import docx
    lib.root.mkdir(parents=True, exist_ok=True)
    doc = docx.Document()
    t = doc.add_table(rows=1, cols=3)
    t.cell(0, 0).merge(t.cell(0, 2)).text = "цена"
    doc.save(str(lib.root / "т.docx"))
    assert "1 раз" in lib.edit("т.docx", "replace", find="цена", replace="цена (новая)")
    assert docx.Document(str(lib.root / "т.docx")).tables[0].cell(0, 0).text == "цена (новая)"


def test_document_vectors_stay_on_this_computer(cfg, store):
    """Модель смысла на чужом сервере: текст документов туда не уходит без разрешения из «Документов»."""
    from altron import semantic
    from tests.conftest import FakeHttp
    http = FakeHttp([], routes={"/api/embed": lambda body: {"embeddings": [[1.0, 0.0]] * len(body["input"])}})
    store.set_setting(semantic.SETTING, "bge-m3")
    store.set_setting("ollama_url", "http://10.0.0.5:11434")
    lib = D.DocLibrary(cfg, store, request=http)
    lib.create("тайна.txt", "секретный проект Омега")
    assert lib.search("проект") and not http.calls
    store.set_setting("docs_external", "always")
    assert lib.search("проект") and http.calls
