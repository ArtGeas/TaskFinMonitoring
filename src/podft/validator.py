# -*- coding: utf-8 -*-
"""Форматно-логический контроль сообщения об операции.

Три уровня контроля (см. проектный документ и тест-план):

Уровень 1 — СХЕМА: JSON Schema Draft-07 (schema/operation_message.schema.json).
           Проверяет типы, обязательность, шаблоны, диапазоны, условные связи
           source <-> risk_score/rule_code, additionalProperties=false.
Уровень 2 — ПРИКЛАДНОЙ ФЛК: сверка кода признака со справочником, пороги
           ст. 6 N 115-ФЗ и приказа Росфинмониторинга от 26.01.2026 N 13,
           идемпотентность operation_id, допуск времени источника.
Уровень 3 — БИЗНЕС-ЛОГИКА: маршрутизация (эскалация в Q-HUMAN), флаги
           обязательного контроля, разрешение конфликтов правила и модели.

Результат уровня: PASS | FAIL(с полем и кодом ошибки) | ESCALATE (операция не
отклоняется, а направляется человеку).
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from jsonschema import Draft7Validator
from jsonschema.exceptions import ValidationError
from jsonschema.validators import extend

from .codes import (E_AMOUNT_RANGE, E_AMOUNT_SCALE, E_CURRENCY_WHITESPACE,
                    E_DUPLICATE, E_FUTURE_TS, E_RULE_CODE_UNKNOWN, E_SCHEMA,
                    E_TIMESTAMP_BOUNDS, IDEMPOTENCY_WINDOW_HOURS, is_known,
                    TIMESTAMP_FUTURE_TOLERANCE_SEC)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCHEMA_PATH = os.path.join(ROOT, "schema", "operation_message.schema.json")

_DT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def _strict_date_time(instance: Any) -> bool:
    """date-time строго: обязателен часовой пояс (Z или смещение)."""
    return isinstance(instance, str) and bool(_DT_RE.match(instance))


def _decimal_multiple_of(validator, multipleOf, instance: Any, schema):
    """multipleOf с десятичной семантикой: без артефактов двоичной арифметики."""
    if not isinstance(instance, (int, float)):
        return
    try:
        value = Decimal(str(instance))
        step = Decimal(str(multipleOf))
        q = value / step
    except (InvalidOperation, ValueError):
        yield ValidationError(
            "%r не кратно %s (допустимо не более 2 знаков после запятой)" % (instance, multipleOf))
        return
    if q != q.to_integral_value():
        yield ValidationError(
            "%r не кратно %s (допустимо не более 2 знаков после запятой)" % (instance, multipleOf))




def _as_dt(value: Any):
    """Парсит date-time; наивные метки считаются UTC (их всё равно отклоняет format)."""
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    return None


def _kw_minimum(validator, minimum, instance: Any, schema):
    """minimum: числа — как в Draft-07; строки date-time — хронологически."""
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if instance < minimum:
            yield ValidationError("%r меньше минимального значения %s" % (instance, minimum))
        return
    if isinstance(instance, str) and isinstance(minimum, str):
        a, b = _as_dt(instance), _as_dt(minimum)
        if a and b and a < b:
            yield ValidationError("%r раньше допустимой границы %s" % (instance, minimum))


def _kw_maximum(validator, maximum, instance: Any, schema):
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if instance > maximum:
            yield ValidationError("%r больше максимального значения %s" % (instance, maximum))
        return
    if isinstance(instance, str) and isinstance(maximum, str):
        a, b = _as_dt(instance), _as_dt(maximum)
        if a and b and a > b:
            yield ValidationError("%r позже допустимой границы %s" % (instance, maximum))


ExtendedDraft7 = extend(Draft7Validator,
                        type_checker=Draft7Validator.TYPE_CHECKER.redefine(
                            "number", lambda v, t: isinstance(t, (int, float)) and not isinstance(t, bool)))
StrictValidator = extend(ExtendedDraft7, validators={
    "multipleOf": _decimal_multiple_of,
    "minimum": _kw_minimum,
    "maximum": _kw_maximum,
})


def parse_ts(value: str) -> Optional[datetime]:
    if not isinstance(value, str) or not _DT_RE.match(value):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def load_schema(now: Optional[datetime] = None) -> Dict[str, Any]:
    """Загрузка схемы и подстановка актуальной верхней границы timestamp.

    Контракт: timestamp не позже текущего времени источника + 5 минут.
    В файле схемы зафиксировано значение на момент сборки; при загрузке оно
    обновляется, чтобы конвейер работал на живом времени.
    """
    with open(SCHEMA_PATH, encoding="utf-8") as fh:
        schema = json.load(fh)
    now = now or datetime.now(timezone.utc)
    schema["properties"]["timestamp"]["maximum"] = (
        now + timedelta(seconds=TIMESTAMP_FUTURE_TOLERANCE_SEC)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    return schema


class FormatCheckerStub:
    """Строгая проверка формата date-time (обязательна часовая зона)."""

    def __init__(self, funcs):
        self._funcs = funcs

    def __contains__(self, item):
        return item in self._funcs

    def __getitem__(self, item):
        return self._funcs[item]

    def check(self, instance, fmt, raise_only_first_failure=False):
        func = self._funcs.get(fmt)
        if func is None:
            return
        if not func(instance):
            from jsonschema.exceptions import FormatError
            raise FormatError("%r не соответствует формату %s (требуется часовая зона)"
                              % (instance, fmt))

    def conforms(self, instance, fmt):
        func = self._funcs.get(fmt)
        return True if func is None else bool(func(instance))


FORMAT_CHECKER = FormatCheckerStub({"date-time": _strict_date_time})


def schema_errors(message: Dict[str, Any], schema: Optional[Dict[str, Any]] = None
                  ) -> List[Tuple[str, str]]:
    """Полный список ошибок схемы: [(путь к полю, сообщение), ...]."""
    schema = schema or load_schema()
    validator = StrictValidator(schema, format_checker=FORMAT_CHECKER)
    out = []
    for err in sorted(validator.iter_errors(message), key=lambda e: list(e.path)):
        path = ".".join(str(p) for p in err.path) or "(корень)"
        out.append((path, err.message))
    return out


# --------------------------------------------------------------------------- #
class DuplicateStore:
    """Окно идемпотентности: повтор operation_id в пределах 24 часов — ошибка."""

    def __init__(self, window_hours: int = IDEMPOTENCY_WINDOW_HOURS):
        self.window = timedelta(hours=window_hours)
        self._seen: Dict[str, datetime] = {}

    def check(self, operation_id: str, ts: Optional[datetime]) -> Optional[str]:
        if ts is None:
            return None
        prev = self._seen.get(operation_id)
        if prev is not None and abs(ts - prev) <= self.window:
            return E_DUPLICATE
        self._seen[operation_id] = ts
        return None


def applevel_checks(message: Dict[str, Any], subject: str, duplicates: DuplicateStore,
                    raw_amount: Optional[str] = None) -> List[Tuple[str, str]]:
    """Прикладной ФЛК: справочники, пороги, идемпотентность, время источника."""
    errors: List[Tuple[str, str]] = []

    code = message.get("rule_code")
    if code and not is_known(code):
        errors.append(("rule_code", "%s: код %r отсутствует в справочнике признаков"
                       % (E_RULE_CODE_UNKNOWN, code)))

    cur_raw = message.get("currency")
    if isinstance(cur_raw, str) and cur_raw != cur_raw.strip():
        errors.append(("currency", "%s: пробелы в значении валюты" % E_CURRENCY_WHITESPACE))

    ts = parse_ts(message.get("timestamp") or "")
    if ts is not None:
        now = datetime.now(timezone.utc)
        if ts > now + timedelta(seconds=TIMESTAMP_FUTURE_TOLERANCE_SEC):
            errors.append(("timestamp", "%s: метка времени позже текущего времени более чем "
                                        "на %d секунд" % (E_FUTURE_TS, TIMESTAMP_FUTURE_TOLERANCE_SEC)))

    if raw_amount is not None:
        frac = raw_amount.split(".")[1] if "." in raw_amount else ""
        if len(frac) > 2:
            errors.append(("amount", "E-AMOUNT-SCALE: более 2 знаков после запятой"))
        try:
            if Decimal(raw_amount) > Decimal(10) ** 12:
                errors.append(("amount", "%s: сумма превышает 10^12" % E_AMOUNT_RANGE))
        except InvalidOperation:
            errors.append(("amount", "E-AMOUNT-SCALE: некорректное числовое значение"))

    dup = duplicates.check(message.get("operation_id", ""), ts)
    if dup:
        errors.append(("operation_id", "%s: дубликат operation_id в окне %d ч"
                       % (dup, IDEMPOTENCY_WINDOW_HOURS)))
    return errors


def business_logic(message: Dict[str, Any], subject: str, rule_hit_codes: List[str],
                   risk_score: Optional[float], flags: Dict[str, Any]) -> Dict[str, Any]:
    """Уровень бизнес-логики: эскалации и флаги. Ничего не отклоняет."""
    escalations: List[str] = []
    if message.get("counterparty_in_sanctions_list") is True:
        escalations.append("BIZ-SANCTIONS: контрагент в санкционном списке/Перечне — "
                           "эскалация независимо от суммы")
    if risk_score is not None and risk_score >= 0.90 and not rule_hit_codes:
        escalations.append("BIZ-CONFLICT: модель >= 0.90 при отсутствии правил — "
                           "эскалация conflict=true")
    if flags.get("mandatory_control"):
        escalations.append("BIZ-MANDATORY: операция подлежит обязательному контролю "
                           "(ст. 6 N 115-ФЗ) — формирование ФЭС ОК")
    if flags.get("real_estate_threshold"):
        escalations.append("BIZ-REALTY: превышен порог по сделке с недвижимостью "
                           "(приказ N 13)")
    return {"escalations": escalations, "escalate": bool(escalations)}


def validate_message(message: Dict[str, Any], subject: str, duplicates: DuplicateStore,
                     raw_amount: Optional[str] = None,
                     schema: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Полный конвейер ФЛК для одного сообщения. Возвращает вердикт."""
    s_errs = schema_errors(message, schema)
    if s_errs:
        return {"verdict": "FAIL", "level": "СХЕМА", "code": E_SCHEMA,
                "field": s_errs[0][0],
                "errors": [{"field": f, "message": m} for f, m in s_errs]}

    a_errs = applevel_checks(message, subject, duplicates, raw_amount)
    if a_errs:
        first = a_errs[0]
        return {"verdict": "FAIL", "level": "ПРИКЛАДНОЙ_ФЛК", "code": first[1].split(":")[0],
                "field": first[0],
                "errors": [{"field": f, "message": m} for f, m in a_errs]}

    return {"verdict": "PASS", "level": "ФЛК_ПРОЙДЕН", "code": "", "field": "", "errors": []}
