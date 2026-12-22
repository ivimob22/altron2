"""Память разговора: что из прошлых реплик показать модели, когда всё целиком уже не помещается.

Разговор хранится целиком (display). Начало длинного разговора пересказано (summary — первые summary_upto
сообщений), остальное передаётся дословно, сколько влезет. Здесь — только чистая логика без сети и базы;
кто и когда пересказывает, решает brain.py.
"""
from __future__ import annotations

import re
from typing import Any

from .prompts import summary_note
from .tools import PRIVATE_SOURCES, is_read_only

KEEP_WHOLE = 4             # последние сообщения передаются целиком
OLD_MESSAGE_CHARS = 600    # более ранние длинные ответы сокращаются до этого размера (своя модель)
CLOUD_HISTORY_CHARS = 60_000   # сколько символов разговора видят Gemini и Grok дословно
CLOUD_OLD_CHARS = 6_000        # и до какого размера сокращаются их давние длинные сообщения
CLAUDE_TAIL_CHARS = 24_000     # сколько последних реплик остаётся дословно после сжатия истории Claude
DIGEST_MESSAGE_CHARS = 4_000   # длиннее этого реплика в пересказ целиком не идёт
NOTE_RESULT_CHARS = 700        # сколько символов каждого результата видит мозг, принявший оборванный ответ


def useful(messages: list[dict]) -> list[dict]:
    """Без пустых (в том числе ответов, от которых осталась одна ошибка) и без того, на что модель отказалась
    отвечать. Начало оборванного ответа остаётся: хозяин его прочитал и может сказать «продолжи»."""
    return [m for m in messages if (m.get("text") or "").strip() and not m.get("refused")]


def size(messages: list[dict]) -> int:
    return sum(len(m["text"]) for m in useful(messages))


def trim_history(messages: list[dict], budget: int, *, keep_whole: int = KEEP_WHOLE,
                 old_chars: int = OLD_MESSAGE_CHARS) -> list[dict]:
    """Последние сообщения, которые помещаются в budget символов: без ошибок и пустых, старые длинные ответы
    сокращены, последние keep_whole — целиком (но не больше половины budget). Набирается с конца; сообщение,
    которое уже не влезает целиком, сокращается (так недавний длинный ответ не пропадает совсем).
    Долговременная память (факты, профиль) сюда не входит: она приходит блоком <context> в новом сообщении."""
    fit = useful(messages)
    out: list[dict] = []
    used = 0
    one = max(old_chars, budget // 2)  # одно сообщение не больше половины: рядом должен остаться и вопрос к нему
    for i in range(len(fit) - 1, -1, -1):
        text = fit[i]["text"].strip()
        limit = old_chars if i < len(fit) - keep_whole else one
        if len(text) > limit:
            text = text[:limit].rstrip() + " […]"
        room = budget - used
        if len(text) > room:
            if room >= 300:
                out.insert(0, {**fit[i], "text": text[:room - 4].rstrip() + " […]"})
            break
        out.insert(0, {**fit[i], "text": text})
        used += len(text)
    return out


def transcript(messages: list[dict], message: str = "") -> list[dict]:
    """Разговор для Gemini, Grok и Ollama: роли чередуются, первым говорит хозяин, последним — message."""
    out: list[dict] = []
    for m in messages:
        role = "user" if m.get("role") == "user" else "assistant"
        text = (m.get("text") or "").strip()
        if not text:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["text"] += "\n\n" + text
        else:
            out.append({"role": role, "text": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    if message:
        if out and out[-1]["role"] == "user":
            out[-1]["text"] += "\n\n" + message
        else:
            out.append({"role": "user", "text": message})
    return out


def tail_start(display: list[dict], upto: int, keep_chars: int) -> int:
    """С какого сообщения оставить разговор дословно: последние реплики примерно на keep_chars символов, всегда
    начиная с хозяина. Не меньше последнего вопроса с ответом; пересказывать нечего — вернёт upto."""
    start = len(display)
    used = 0
    for i in range(len(display) - 1, upto - 1, -1):
        used += len(str(display[i].get("text") or ""))
        if used > keep_chars and start < len(display):
            break
        if display[i].get("role") == "user":
            start = i
    return start if start < len(display) else upto


def _digest_cap(limit: int) -> int:
    """До какого размера сокращается реплика в пересказе: вопрос с ответом должны поместиться вместе."""
    return min(DIGEST_MESSAGE_CHARS, max(300, limit // 3))


def fits_until(display: list[dict], start: int, end: int, limit: int) -> int:
    """До какого сообщения (перед репликой хозяина) кусок ещё влезет в limit символов: очень длинный разговор
    пересказывается по частям, иначе его начало пропало бы. limit — без прежнего пересказа."""
    good, used, cap = start, 0, _digest_cap(limit)
    for i in range(start, end):
        used += min(len(str(display[i].get("text") or "")), cap) + 20
        if used > limit and good > start:
            break
        if i + 1 == end or display[i + 1].get("role") == "user":
            good = i + 1
    return good


def digest_text(messages: list[dict], previous: str, limit: int) -> str:
    """Текст для пересказа: прежний пересказ и реплики. Слишком длинное сокращается, прежний пересказ — никогда."""
    head = f"[Ранее]\n{previous}\n\n" if previous else ""
    lines, cap = [], _digest_cap(limit - len(head))
    for m in useful(messages):
        text = m["text"].strip()
        if len(text) > cap:
            text = text[:cap].rstrip() + " […]"
        lines.append(f"{'Хозяин' if m.get('role') == 'user' else 'Джарвис'}: {text}")
    body = "\n\n".join(lines)
    return head + body[-max(1000, limit - len(head)):]


def claude_history(display: list[dict], summary: str) -> list[dict]:
    """История Claude с чистого листа: пересказ начала и последние реплики дословно, обычным текстом.
    Так после сжатия (или если прежнюю историю Anthropic не приняла) разговор продолжается с того же места."""
    tail = transcript(trim_history(display, CLAUDE_TAIL_CHARS, keep_whole=8, old_chars=2000))
    if tail and tail[-1]["role"] == "user":
        tail.append({"role": "assistant", "text": "(Ответа на это не было.)"})
    out = [{"role": m["role"], "content": [{"type": "text", "text": m["text"]}]} for m in tail]
    if out and summary:
        out[0]["content"].insert(0, {"type": "text", "text": f"<context>\n{summary_note(summary)}\n</context>"})
    return out


# ---------- ответ, оборванный на середине ----------
def carries_private(journal: list[dict]) -> bool:
    """Читались ли в этом ответе документы или экран: такое без согласия нельзя передать внешнему ИИ."""
    return any(e["name"] in PRIVATE_SOURCES and not e["error"] for e in journal)


def without_private(journal: list[dict]) -> list[dict]:
    """Журнал для внешнего мозга: без прочитанного своей моделью и без того, что она после этого искала и считала
    (в запросе могло быть прочитанное). Понадобится — прочитает сам, с согласия хозяина."""
    first = next((i for i, e in enumerate(journal) if e["name"] in PRIVATE_SOURCES), len(journal))
    return [e for i, e in enumerate(journal) if e["name"] not in PRIVATE_SOURCES
            and (i < first or not is_read_only(e["name"], e["args"]))]


def handover_note(journal: list[dict], said: str, hide_private: bool = False) -> str:
    """Что сказать мозгу, который заканчивает оборванный ответ: что уже сделано и что хозяин уже прочитал.
    hide_private — своя модель читала документы или экран, а отвечать будет внешняя: содержимое, сказанный
    по нему текст и подробности сделанного не передаются."""
    lines = ["(Служебное: ответ на это сообщение уже начинали, но он оборвался из-за сбоя связи с моделью. "
             "Закончи его.)"]
    done = [e for e in (without_private(journal) if hide_private else journal) if not e["error"]]
    if done:
        lines.append("Уже выполнено — второй раз не делай, пользуйся результатами:")
        for e in done:
            change = not is_read_only(e["name"], e["args"])
            if hide_private and change:
                shown = {k: v for k, v in e["args"].items() if k in ("path", "action", "name")}
                if e["args"].get("url"):  # после адреса сайта могло стоять прочитанное
                    shown["url"] = re.sub(r"^(\w+://)?([^/?#]*).*", r"\1\2", str(e["args"]["url"]), flags=re.DOTALL)
                result = "готово"
            else:
                shown, result = e["args"], e["out"][:NOTE_RESULT_CHARS]
            args = ", ".join(f"{k}={str(v)[:120]}" for k, v in shown.items())
            lines.append(f"- {e['name']}({args}){' [сделано]' if change else ''} → {result}")
    if hide_private:
        lines.append("Содержимое личных документов тебе не передано. Если без него не ответить, запроси его "
                     "инструментом: хозяина спросят о согласии.")
    elif said:
        lines.append(f"Хозяин уже видит начало ответа: «{said[-1500:]}». Продолжи с этого места, не повторяя сказанного.")
    return "\n".join(lines)


def glue(before: str, piece: str) -> str:
    """Текст после вызова инструмента — новый абзац: «Сейчас посмотрю.» + «В Москве +5» не должны слипаться."""
    if not before.strip() or before.endswith("\n\n") or piece.startswith("\n\n"):
        return piece
    return ("\n" if before.endswith("\n") or piece.startswith("\n") else "\n\n") + piece


def resume(before: str, piece: str) -> str:
    """Продолжение оборванной фразы: пробел, если слова иначе слипнутся."""
    if before and not before[-1].isspace() and piece[:1].isalnum():
        return " " + piece
    return piece


def without_open_searches(content: list[dict]) -> list[dict]:
    """Ответ Claude без вызовов поиска, которые так и не получили результата: с ними история была бы неверной."""
    done = {b.get("tool_use_id") for b in content if b.get("tool_use_id")}
    out = [b for b in content if b.get("type") != "server_tool_use" or b.get("id") in done]
    return out if any(b.get("type") not in ("thinking", "redacted_thinking") for b in out) else []


def closing(history: list[dict]) -> list[Any]:
    """id вызовов инструментов в конце истории Claude, на которые ещё нет результата."""
    last = history[-1] if history else None
    if not last or last.get("role") != "assistant" or not isinstance(last.get("content"), list):
        return []
    return [b.get("id") for b in last["content"] if isinstance(b, dict) and b.get("type") == "tool_use"]
