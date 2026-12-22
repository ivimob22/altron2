"""Умная память 2.0: миграция старой базы, категории, секреты, повторы, поиск по смыслу, граф, копии."""
from __future__ import annotations

import datetime as dt
import sqlite3

import pytest

from altron import memory, semantic, storage
from altron.memory import Memory, MemoryRefused
from altron.storage import Store
from tests.conftest import FakeHttp


@pytest.fixture
def mem(cfg, store):
    return Memory(cfg, store)


def v2_db(path):
    """База Джарвиса 2.2 (схема 2): факты с важностью, без категорий, документов и задач."""
    con = sqlite3.connect(path)
    con.executescript(storage.SCHEMA)
    for sql in storage.MIGRATIONS[1] + storage.MIGRATIONS[2]:
        con.execute(sql)
    con.executescript(storage.FTS_SCHEMA)
    con.execute("INSERT INTO facts(text, created, important) VALUES ('Хозяин живёт в Москве', '2026-01-01T10:00:00', 1)")
    con.execute("INSERT INTO facts(text, created) VALUES ('У хозяина кошка Мурка', '2026-02-01T10:00:00')")
    con.execute("PRAGMA user_version = 2")
    con.commit()
    con.close()


def test_migration_from_v2_keeps_facts_and_adds_columns(tmp_path):
    db = tmp_path / "altron.db"
    v2_db(db)
    s = Store(db)
    try:
        assert s.version == storage.SCHEMA_VERSION == 4
        assert s.backup_path and s.backup_path.exists()          # копия перед обновлением
        facts = s.all_facts()
        assert [f["text"] for f in facts] == ["Хозяин живёт в Москве", "У хозяина кошка Мурка"]
        assert facts[0]["important"] == 1 and facts[0]["category"] == "" and facts[0]["priority"] == 1
        assert s.important_facts()[0]["text"] == "Хозяин живёт в Москве"
        assert s.search_facts("кошка")[0]["text"] == "У хозяина кошка Мурка"   # FTS работает и после миграции
        for table in ("vectors", "documents", "doc_chunks", "doc_history", "tasks", "vision_history"):
            assert s.rows(f"SELECT count(*) AS n FROM {table}")[0]["n"] == 0
    finally:
        s.close()
    s2 = Store(db)                       # повторное открытие — без новой миграции и копии
    assert s2.backup_path is None and s2.version == 4
    s2.close()


def test_categories_topics_and_sources(mem):
    r = mem.add("Хозяин работает над проектом ALTRON: разработка новых функций", source="тест")
    f = r["fact"]
    assert f["category"] == "projects" and f["topic"] == "ALTRON" and f["source"] == "тест"
    assert mem.add("Хозяин любит кофе без сахара")["fact"]["category"] == "preferences"
    assert mem.add("У хозяина видеокарта RTX 4060")["fact"]["category"] == "tech"
    assert mem.add("День рождения жены 5 мая")["fact"]["category"] == "events"
    r = mem.add("Сдать отчёт клиенту", category="tasks", topic="Работа / Отчёты", priority=2)
    assert r["fact"]["topic"] == "Работа/Отчёты" and r["fact"]["priority"] == 2
    with pytest.raises(ValueError):
        mem.add("x" * 10, category="нет такой")


@pytest.mark.parametrize("text", [
    "Мой пароль от почты qwerty123",
    "Ключ Claude: sk-ant-api03-abcdefghijklmnopqrstuvwxyz",
    "Карта 4111 1111 1111 1111, срок 12/28",
    "Токен GitHub ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    "CVV 123 на обороте",
    "Ключ Gemini AIzaSyA1234567890abcdefghijklmnopqrstuv",
    "-----BEGIN RSA PRIVATE KEY-----",
])
def test_secrets_are_never_saved(mem, store, text):
    with pytest.raises(MemoryRefused):
        mem.add(text)
    assert not store.all_facts()


def test_normal_numbers_are_not_secrets():
    assert memory.find_secret("Хозяину 35 лет, дочь родилась в 2019 году") is None
    assert memory.find_secret("Телефон мамы записан в контактах") is None
    assert memory.find_secret("Видеокарта RTX 4060 на 8 ГБ") is None


def test_duplicates_merge_and_conflicts(mem, store):
    first = mem.add("Хозяин живёт в Москве")
    again = mem.add("Хозяин живет в Москве")                     # то же другими буквами — повтор
    assert not again["new"] and again["duplicate_of"] == first["id"] and len(store.all_facts()) == 1
    moved = mem.add("Хозяин живёт в Казани")
    assert moved["new"] and moved["conflicts"][0]["id"] == first["id"]   # подсказка: старое устарело?
    review = mem.review()
    assert review["conflicts"][0]["old"]["id"] == first["id"]
    a = store.add_fact("Хозяин любит зелёный чай")[0]
    b = store.add_fact("Хозяин очень любит зелёный чай")[0]
    store.update_fact(b, important=True)
    groups = mem.duplicates()
    assert any({a, b} <= {f["id"] for f in g} for g in groups)
    merged = mem.merge([a, b], "Хозяин любит зелёный чай без сахара")
    assert merged["id"] == a and merged["important"] == 1 and store.get_fact(b) is None
    assert merged["text"] == "Хозяин любит зелёный чай без сахара"


def test_semantic_search_and_related(mem):
    mem.add("У хозяина видеокарта RTX 4060")
    mem.add("Хозяин живёт в Москве")
    mem.add("У хозяина кошка Мурка")
    assert mem.search("какой у меня компьютер")[0]["text"] == "У хозяина видеокарта RTX 4060"
    assert mem.search("мой питомец")[0]["text"] == "У хозяина кошка Мурка"
    assert mem.search("в каком городе я живу")[0]["text"] == "Хозяин живёт в Москве"
    a = mem.add("Проект ALTRON: голосовой режим")["id"]
    b = mem.add("Проект ALTRON: новый интерфейс")["id"]
    assert b in [f["id"] for f in mem.related(a)]


def test_expired_and_stale_are_not_used(mem, store):
    old = mem.add("Хозяин в отпуске до пятницы", expires="2020-01-01")["id"]
    stale = mem.add("Хозяин пользуется Windows 7")["id"]
    store.update_fact(stale, stale=1)
    assert not mem.search("отпуск") and not mem.search("Windows")
    assert mem.search("Windows", include_stale=True)
    assert old in [f["id"] for f in mem.review()["expired"]]
    assert [f["id"] for f in store.purge_expired_facts()] == [old]
    assert memory.expires_in(7) == (dt.date.today() + dt.timedelta(days=7)).isoformat()


def test_graph_tree_and_click_details(mem, store):
    store.update_profile(name="Алмас")
    mem.add("Хозяин работает над проектом ALTRON", topic="ALTRON/Разработка")
    mem.add("Нужно добавить новые функции в ALTRON", category="projects", topic="ALTRON/Разработка/Новые функции")
    mem.add("Хозяин любит кофе")
    g = mem.graph()
    nodes = {n["id"]: n for n in g["nodes"]}
    assert nodes["root"]["label"] == "Алмас"
    assert "cat:projects" in nodes and nodes["cat:projects"]["label"] == "Проекты"
    path = [n["label"] for n in g["nodes"] if n["kind"] == "topic" and n["category"] == "projects"]
    assert path == ["ALTRON", "Разработка", "Новые функции"]   # Пользователь → Проекты → ALTRON → Разработка → …
    tree = {(e["a"], e["b"]) for e in g["edges"] if e["kind"] == "tree"}
    assert ("root", "cat:projects") in tree and ("cat:projects", "topic:projects:ALTRON") in tree
    assert ("topic:projects:ALTRON", "topic:projects:ALTRON/Разработка") in tree
    facts = [n for n in g["nodes"] if n["kind"] == "fact"]
    assert all(n["fact"] for n in facts) and len(facts) == 3


def test_export_import_and_restore_from_backup(mem, store, cfg):
    mem.add("Хозяин любит горы", important=True)
    mem.add("Хозяин играет на гитаре")
    store.update_profile(name="Алмас")
    data = mem.export()
    assert data["format"] == "jarvis-memory" and len(data["facts"]) == 2
    backup = store.backup(reason="test")
    store.delete_fact(store.all_facts()[0]["id"])
    data["facts"].append({"text": "Пароль от wifi: 12345678"})        # секрет из файла не загружается
    r = mem.import_data(data, "merge")
    assert r == {"added": 1, "skipped": 1, "secrets": 1, "backup": None}
    assert {f["text"] for f in store.all_facts()} == {"Хозяин любит горы", "Хозяин играет на гитаре"}
    assert [f for f in store.all_facts() if f["text"] == "Хозяин любит горы"][0]["important"] == 1
    # восстановление из копии базы
    store.delete_fact(store.all_facts()[0]["id"])
    names = [b["name"] for b in mem.backups()]
    assert backup.name in names
    r = mem.import_data(mem.read_backup(backup.name), "replace")
    assert r["added"] == 2 and r["backup"]                             # перед заменой — новая копия
    assert len(store.all_facts()) == 2
    with pytest.raises(ValueError):
        mem.read_backup("../altron.db")
    with pytest.raises(ValueError):
        mem.import_data({"nope": 1})


def test_auto_memory_switch(mem):
    assert mem.auto_enabled()
    mem.set_auto(False)
    assert not mem.auto_enabled() and mem.stats()["auto"] is False


def test_ollama_embeddings_are_cached_and_fall_back(cfg, store):
    store.set_setting(semantic.SETTING, "bge-m3")
    vecs = {"Хозяин живёт в Москве": [1.0, 0.0], "У хозяина кошка": [0.0, 1.0], "где мой дом": [0.9, 0.1]}
    http = FakeHttp([], routes={"/api/embed": lambda body: {"embeddings": [vecs.get(t, [0.5, 0.5]) for t in body["input"]]}})
    m = Memory(cfg, store, request=http)
    m.sem._request = http
    store.add_fact("Хозяин живёт в Москве")
    store.add_fact("У хозяина кошка")
    hits = m.search("где мой дом")
    assert hits[0]["text"] == "Хозяин живёт в Москве" and m.sem.mode()["kind"] == "ollama"
    calls = len(http.calls)
    m.search("где мой дом")
    assert len(http.calls) == calls + 1                      # векторы фактов взяты из базы, считается только запрос
    assert store.rows("SELECT count(*) AS n FROM vectors")[0]["n"] == 2
    http.routes["/api/embed"] = ConnectionError("нет Ollama")
    assert m.search("Москва")[0]["text"] == "Хозяин живёт в Москве"  # Ollama выключена — встроенный поиск
    assert m.sem.last_error


def test_similarity_basics():
    assert semantic.similarity("ALTRON", "альтрона") > 0.2
    assert semantic.similarity("Хозяин живёт в Москве", "который час") < 0.05
    assert semantic.similarity("одно и то же", "одно и то же") == pytest.approx(1.0)


def test_scheduler_removes_expired_facts(store):
    from altron.events import EventBus
    from altron.scheduler import ReminderLoop
    bus = EventBus()
    q = bus.subscribe()
    keep = store.add_fact("Хозяин любит чай")[0]
    old = store.add_fact("Хозяин в командировке", expires="2020-05-01")[0]
    removed = ReminderLoop(store, bus).maintenance()
    assert [f["id"] for f in removed] == [old] and store.get_fact(keep) and not store.get_fact(old)
    assert q.get_nowait() == {"type": "memory_changed", "removed": [old]}


# ---------- найдено при проверке проекта ----------
def test_opposite_and_changed_facts_are_not_duplicates(mem, store):
    mem.add("Хозяин ест рыбу")
    r = mem.add("Хозяин не ест рыбу")
    assert r["new"] and r["conflicts"]                      # сохранён и показан как противоречие
    mem.add("День рождения мамы хозяина 5 мая")
    r = mem.add("День рождения мамы хозяина 15 мая")
    assert r["new"] and r["conflicts"]
    assert not mem.duplicates()


def test_repeated_fact_wakes_up_stale_and_expired(mem, store):
    fid = mem.add("Хозяин ходит в бассейн")["id"]
    store.update_fact(fid, stale=True)
    r = mem.add("Хозяин ходит в бассейн")
    assert r["id"] == fid and not r["fact"]["stale"]
    store.update_fact(fid, expires="2020-01-01")
    assert mem.add("Хозяин ходит в бассейн")["fact"]["expires"] == ""
    assert mem.search("бассейн")


def test_merge_is_safe_with_repeats_and_clashes(mem, store):
    a = mem.add("Хозяин любит чай")["id"]
    with pytest.raises(ValueError):
        mem.merge([a, a])
    assert store.get_fact(a)
    b, c = mem.add("Хозяин пьёт чёрный чай по утрам")["id"], mem.add("У хозяина есть кот Барсик")["id"]
    with pytest.raises(ValueError):
        mem.merge([a, b], text="У хозяина есть кот Барсик")   # такой факт уже есть отдельно
    assert store.get_fact(a) and store.get_fact(b) and store.get_fact(c)


def test_import_keeps_priority_and_checks_before_replacing(mem, store):
    mem.add("Хозяин любит чай")
    with pytest.raises(ValueError):
        mem.import_data({"facts": ["мусор", 5]}, mode="replace")   # ни одного факта — память не стираем
    assert store.all_facts()
    mem.import_data({"facts": [{"text": "неважное", "priority": 0}, {"text": "странное", "priority": 99, "uses": "много"}]},
                    mode="replace")
    assert {f["text"]: f["priority"] for f in store.all_facts()} == {"неважное": 0, "странное": 2}


def test_backup_is_read_from_folder_with_special_characters(tmp_path):
    from types import SimpleNamespace
    folder = tmp_path / "папка #1 100%25"
    folder.mkdir()
    s = Store(folder / "altron.db")
    s.add_fact("Хозяин любит чай")
    name = s.backup(reason="test").name
    cfg = SimpleNamespace(get=lambda *a: None, provider_key=lambda p: "")
    assert Memory(cfg, s).read_backup(name)["facts"][0]["text"] == "Хозяин любит чай"
    s.close()
