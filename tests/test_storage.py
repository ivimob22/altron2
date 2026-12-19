"""База Джарвиса: обновление старой базы без потери данных, копия перед обновлением, правка памяти, поиск."""
from __future__ import annotations

import json
import sqlite3

import pytest

from altron import storage
from altron.storage import Store


def old_db(path):
    """База Джарвиса 0.3.0: схема без версии (user_version 0), с памятью, разговором и настройками."""
    con = sqlite3.connect(path)
    con.executescript(storage.SCHEMA)
    con.executescript(storage.FTS_SCHEMA)
    con.execute("INSERT INTO facts(text, created) VALUES ('Хозяин живёт в Москве', '2026-01-01T10:00:00')")
    con.execute("INSERT INTO profile VALUES ('name', 'Алмас')")
    con.execute("INSERT INTO settings VALUES ('brain', 'ollama')")
    con.execute("INSERT INTO chats(id, title, created, updated, display) VALUES ('c1', 'Погода', '2026-01-01', "
                "'2026-01-01', ?)", (json.dumps([{"role": "user", "text": "Какая погода в Казани?"}],
                                                ensure_ascii=False),))
    con.commit()
    con.close()


def test_old_database_is_upgraded_and_backed_up(tmp_path):
    db = tmp_path / "altron.db"
    old_db(db)
    s = Store(db)
    assert s.version == storage.SCHEMA_VERSION
    assert s.backup_path and s.backup_path.parent == tmp_path / "backups"
    # всё на месте
    assert s.list_facts()[0]["text"] == "Хозяин живёт в Москве" and s.list_facts()[0]["important"] == 0
    assert s.profile() == {"name": "Алмас"} and s.get_setting("brain") == "ollama"
    assert s.get_chat("c1")["display"][0]["text"] == "Какая погода в Казани?"
    assert s.search_facts("москва")[0]["text"] == "Хозяин живёт в Москве"     # FTS5 работает
    # в копии — база как была до обновления
    con = sqlite3.connect(s.backup_path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == 0
    assert con.execute("SELECT text FROM facts").fetchone()[0] == "Хозяин живёт в Москве"
    con.close()
    s.close()
    again = Store(db)                       # второй запуск — обновлять нечего, новых копий нет
    assert again.backup_path is None and len(list((tmp_path / "backups").iterdir())) == 1
    again.close()


def test_new_database_needs_no_backup(tmp_path):
    s = Store(tmp_path / "altron.db")
    assert s.version == storage.SCHEMA_VERSION and s.backup_path is None
    assert not (tmp_path / "backups").exists()
    s.close()


def test_database_from_newer_altron_is_left_alone(tmp_path):
    db = tmp_path / "altron.db"
    Store(db).close()
    con = sqlite3.connect(db)
    con.execute("PRAGMA user_version = 99")
    con.commit()
    con.close()
    s = Store(db)
    assert s.version == 99 and s.backup_path is None
    s.close()


def test_failed_migration_changes_nothing(tmp_path, monkeypatch):
    db = tmp_path / "altron.db"
    old_db(db)
    monkeypatch.setitem(storage.MIGRATIONS, 2, ["CREATE INDEX broken ON nowhere(x)"])
    with pytest.raises(RuntimeError) as e:
        Store(db)
    assert "Копия базы до обновления" in str(e.value)
    con = sqlite3.connect(db)
    assert con.execute("PRAGMA user_version").fetchone()[0] == 0
    assert "important" not in [r[1] for r in con.execute("PRAGMA table_info(facts)")]   # откат целиком
    con.close()
    monkeypatch.undo()
    s = Store(db)                                   # следующий запуск — обновится как надо
    assert s.version == storage.SCHEMA_VERSION and s.list_facts()[0]["text"] == "Хозяин живёт в Москве"
    s.close()


def test_backups_are_rotated(tmp_path):
    s = Store(tmp_path / "altron.db")
    for _ in range(storage.KEEP_BACKUPS + 3):
        s.backup()
    assert len(list((tmp_path / "backups").glob("altron-*.db"))) == storage.KEEP_BACKUPS
    s.close()


def test_facts_edit_important_and_search(store):
    a, _ = store.add_fact("У хозяина аллергия на орехи")
    b, _ = store.add_fact("Хозяин любит чай с мятой")
    assert store.update_fact(a, important=True)["important"] == 1
    assert [f["id"] for f in store.list_facts()][0] == a               # важные сверху
    assert store.important_facts() == [{"id": a, "text": "У хозяина аллергия на орехи",
                                        "created": store.list_facts()[0]["created"]}]
    store.update_fact(b, text="Хозяин любит зелёный чай")
    assert store.search_facts("зелёный")[0]["id"] == b           # поиск видит исправленный текст
    assert not store.search_facts("мятой")
    with pytest.raises(ValueError):
        store.update_fact(b, text="У хозяина аллергия на орехи")      # дубликат
    with pytest.raises(ValueError):
        store.update_fact(b, text="   ")
    assert store.update_fact(999, important=True) is None
    assert [f["id"] for f in store.list_facts(query="орехи")] == [a]


def test_chats_are_searched_with_snippet(store):
    c1 = store.create_chat(title="Отпуск")
    store.save_chat(c1, display=[{"role": "user", "text": "Найди билеты в Казань на май"},
                                 {"role": "assistant", "text": "Вот варианты поездов в Казань."}])
    c2 = store.create_chat(title="Работа")
    store.save_chat(c2, display=[{"role": "user", "text": "Напомни про отчёт"}])
    found = store.search_chats("казани")
    assert [c["id"] for c in found] == [c1] and "Казань" in found[0]["snippet"]
    assert store.search_chats("отчёт")[0]["id"] == c2 and store.search_chats("") == []
