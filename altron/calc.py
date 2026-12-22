"""Точный счёт для инструмента calculate: арифметика, проценты, корни и дни между датами.

Языковые модели, особенно маленькие, ошибаются в вычислениях, но хорошо составляют выражение. Выражение
разбирается в дерево (ast) и считается по узлам: разрешены только числа, действия и функции из FUNCS.
Имена, атрибуты, вызовы чего-то другого и огромные степени отклоняются — кода здесь выполнить нельзя.
"""
from __future__ import annotations

import ast
import datetime as dt
import math
import operator
import re
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

MAX_CHARS = 400
MAX_BITS = 20_000  # предел размера числа: 9**9**9 не должно занять процессор и память


class CalcError(Exception):
    """Выражение не посчитать; текст — что исправить."""


def _day(value: Any) -> dt.date:
    if isinstance(value, dt.date):
        return value
    try:
        text = str(value).strip()
        m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text)
        return dt.date(int(m[3]), int(m[2]), int(m[1])) if m else dt.date.fromisoformat(text[:10])
    except ValueError:
        raise CalcError(f"дата «{value}»: нужен вид ГГГГ-ММ-ДД") from None


def _pow(a: Any, b: Any) -> Any:
    if isinstance(a, int) and isinstance(b, int) and abs(a) > 1 and b > 0 and a.bit_length() * b > MAX_BITS:
        raise CalcError("слишком большая степень")
    return a ** b


def _mul(a: Any, b: Any) -> Any:
    if isinstance(a, int) and isinstance(b, int) and a.bit_length() + b.bit_length() > MAX_BITS:
        raise CalcError("слишком большое число")
    return a * b


def _factorial(n: Any) -> int:
    if not isinstance(n, int) or not 0 <= n <= 1000:
        raise CalcError("factorial: целое число от 0 до 1000")
    return math.factorial(n)


def _round(x: Any, digits: Any = 0) -> Any:
    """Округление, как в школе и в чеке: 2.5 → 3, 2.675 → 2.68 (round в Python дал бы 2 и 2.67)."""
    digits = int(digits)
    if abs(digits) > 300:
        raise CalcError("round: слишком много знаков")
    if isinstance(x, int):  # round(1234, -2) → 1200
        unit = 10 ** max(0, -digits)
        whole = (abs(x) + unit // 2) // unit * unit
        return whole if x >= 0 else -whole
    with localcontext() as exact:
        exact.prec = 700  # столько цифр может быть у самого длинного float, округлённого до 300 знаков
        value = Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return int(value) if digits <= 0 else float(value)


OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: _mul, ast.Div: operator.truediv,
       ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: _pow,
       ast.USub: operator.neg, ast.UAdd: operator.pos}
FUNCS = {"sqrt": math.sqrt, "abs": abs, "round": _round, "min": min, "max": max, "floor": math.floor,
         "ceil": math.ceil, "log": math.log, "log10": math.log10, "log2": math.log2, "exp": math.exp,
         "sin": math.sin, "cos": math.cos, "tan": math.tan, "radians": math.radians, "degrees": math.degrees,
         "factorial": _factorial, "hypot": math.hypot,
         "days": lambda a, b: (_day(b) - _day(a)).days,
         "date": lambda a, n: _day(a) + dt.timedelta(days=int(n))}
CONSTS = {"pi": math.pi, "e": math.e}


def _prepare(text: str) -> str:
    """Запись, какой её пишут люди и модели, → выражение: «15% от 2 400», «2,5 × 3», «2^10»."""
    text = text.strip().rstrip("=?").strip()
    for old, new in (("×", "*"), ("·", "*"), ("÷", "/"), ("−", "-"), ("–", "-"), ("^", "**"), ("√", "sqrt")):
        text = text.replace(old, new)
    if "'" in text or '"' in text:  # с датами в кавычках ничего не подменяем
        return text
    text = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))", "", text)
    text, english = re.subn(r"%\s*of\b", "% от", text, flags=re.IGNORECASE)
    if not re.search(r"[A-Za-z]", text):  # без функций запятая между цифрами — десятичная
        for m in reversed(list(_GROUPS.finditer(text))):  # 1,234,567 и «15% of 2,400» — тысячи
            if m.group().count(",") == 1 and not english:
                raise CalcError(f"«{m.group()}» — это {m.group().replace(',', '')} или {m.group().replace(',', '.')}? "
                                "Запиши без запятой")
            text = text[:m.start()] + m.group().replace(",", "") + text[m.end():]
        text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = _percent_of(text)
    if re.search(rf"(?<![\d.][eE])[+-]\s*{_NUM}\s*%(?!\s*[\d(\w.])", text):  # 1000 − 20%: от чего процент — неясно
        raise CalcError("процент с плюсом или минусом неоднозначен: запиши 1000*(1 - 20/100) или 1000 - 20% от 1000")
    text = re.sub(rf"(?<![\w.])({_NUM})\s*%(?!\s*[\d(\w.])", r"(\1/100)", text)
    return text


_NUM = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_GROUPS = re.compile(r"(?<![\d.,])[1-9]\d{0,2}(?:,\d{3})+(?![\d,])")
_PERCENT_OF = re.compile(r"\s*%\s*от\s*", re.IGNORECASE)
_BEFORE = re.compile(_NUM + "$")
_AFTER = re.compile(rf"[-+]?\s*(?:{_NUM}|[A-Za-z_][A-Za-z0-9_]*)?\s*")
_TAIL_PERCENT = re.compile(r"\s*%(?!\s*[\d(\w.])")
_POWER = re.compile(r"\s*\*\*\s*")


def _percent_of(text: str) -> str:
    """«15% от 2000» → «((15)*(2000)/100)». Скобки обязательны: 300 / 15% от 2000 — это 300 / 300."""
    while True:
        found = None
        for found in _PERCENT_OF.finditer(text):  # с последнего: «10% от 20% от 500» — сначала 20% от 500
            pass
        if found is None:
            return text
        start, end = _operand_before(text, found.start()), _operand_after(text, found.end())
        text = f"{text[:start]}(({text[start:found.start()]})*({text[found.end():end]})/100){text[end:]}"


def _operand_before(text: str, end: int) -> int:
    """Где начинается число или скобка, которые заканчиваются в end."""
    if text[:end].endswith(")"):
        depth = 0
        for i in range(end - 1, -1, -1):
            depth += (text[i] == ")") - (text[i] == "(")
            if depth == 0:
                return len(text[:i]) - len(re.search(r"[A-Za-z0-9_]*$", text[:i]).group())
    else:
        m = _BEFORE.search(text[:end])
        if m:
            return m.start()
    raise CalcError("перед «% от» нужно число, например 15% от 2000")


def _operand_after(text: str, start: int) -> int:
    """Где заканчивается то, от чего берётся процент: число, скобка, функция или степень."""
    m = _AFTER.match(text, start)
    end = m.end()
    if text[end:end + 1] == "(":
        depth = 0
        for end in range(end, len(text)):
            depth += (text[end] == "(") - (text[end] == ")")
            if depth == 0:
                end += 1
                break
        else:
            raise CalcError("не закрыта скобка")
    elif not re.search(r"[A-Za-z0-9_]", m.group()):
        raise CalcError("после «% от» нужно число, например 15% от 2000")
    percent = _TAIL_PERCENT.match(text, end)  # «20% от 50%»
    if percent:
        return percent.end()
    power = _POWER.match(text, end)
    return _operand_after(text, power.end()) if power else end


def evaluate(expression: str, today: dt.date | None = None) -> str:
    """«15% от 2400» → «15% от 2400 = 360». CalcError — с объяснением."""
    source = " ".join(str(expression).split())
    if not source:
        raise CalcError("пустое выражение")
    if len(source) > MAX_CHARS:
        raise CalcError("выражение слишком длинное — раздели на части")
    try:
        tree = ast.parse(_prepare(source), mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise CalcError(f"не понимаю выражение «{source}»: нужны числа, + - * / ** и скобки") from None
    try:
        value = _node(tree.body, today or dt.date.today())
    except CalcError:
        raise
    except ZeroDivisionError:
        raise CalcError("деление на ноль") from None
    except (ArithmeticError, ValueError, TypeError, RecursionError) as e:
        raise CalcError(f"не посчитать: {e}") from None
    return f"{source} = {_show(value)}"


def _node(node: ast.AST, today: dt.date) -> Any:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name) and node.id in CONSTS:
        return CONSTS[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        a, b = _node(node.left, today), _node(node.right, today)
        if isinstance(a, dt.date) and isinstance(b, dt.date) and isinstance(node.op, ast.Sub):
            return (a - b).days
        if isinstance(a, dt.date) and isinstance(b, int) and isinstance(node.op, (ast.Add, ast.Sub)):
            return a + dt.timedelta(days=b if isinstance(node.op, ast.Add) else -b)
        if isinstance(a, (str, dt.date)) or isinstance(b, (str, dt.date)):
            raise CalcError("даты складывают функциями: days('2026-01-01', '2026-02-01'), date('2026-01-01', 30)")
        return OPS[type(node.op)](a, b)
    if isinstance(node, ast.UnaryOp) and type(node.op) in OPS:
        return OPS[type(node.op)](_node(node.operand, today))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        args = [_node(a, today) for a in node.args]
        if node.func.id == "today" and not args:
            return today
        if node.func.id in FUNCS:
            return FUNCS[node.func.id](*args)
    name = getattr(getattr(node, "func", node), "id", "")
    raise CalcError((f"«{name}» здесь нет. " if name else "так считать нельзя. ")
                    + f"Доступны + - * / // % ** и функции: {', '.join(sorted(FUNCS))}, today()")


def _show(value: Any) -> str:
    if isinstance(value, dt.date):
        week = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
        return f"{value.isoformat()} ({week[value.weekday()]})"
    if isinstance(value, complex):
        raise CalcError("корень из отрицательного числа")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CalcError("результат слишком большой")
        value = float(f"{value:.12g}")  # без хвостов вида 0.30000000000000004
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    text = str(value)
    return text if len(text) <= 400 else f"{text[:40]}… (всего {len(text)} цифр)"
