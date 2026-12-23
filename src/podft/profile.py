# -*- coding: utf-8 -*-
"""Профиль активности клиента.

Медленно меняющиеся поля (обновляются батчем 1 раз в сутки по итогам дня) и
быстро меняющиеся поля (пересчитываются в потоке на каждую операцию) — см.
SLOW_FIELDS / FAST_FIELDS. Профиль является источником данных для движка правил
(признаки 1402, 1406, 1411, 1414, 1425, 1428, 1430, 1433) и для скоринг-модели.

Реализация — стандартная библиотека, без внешних зависимостей.
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, List, Optional

SCHEMA_VERSION = "profile-1.0"

# медленно меняющиеся: пересчёт раз в сутки (ночной батч)
SLOW_FIELDS = (
    "monthly_turnover_avg",
    "avg_operation_amount",
    "typical_channel",
    "operation_code_distribution",
    "operations_per_day_avg",
    "operations_per_week_avg",
    "hour_histogram",
    "weekday_histogram",
    "counterparties_weights",
    "tax_share",
    "segment",
    "declared_activity",
    "registration_age_days",
    "authorized_capital_rub",
)

# быстро меняющиеся: пересчёт в потоке
FAST_FIELDS = (
    "inflow_sum_1d",
    "outflow_sum_1d",
    "cash_out_1d",
    "distinct_senders_1d",
    "distinct_payees_1d",
    "payouts_to_individuals_count_1d",
    "cash_share_week",
    "last_operation_at",
    "operations_today",
    "dormant_days",
)

LIST_FIELDS = ("slow_fields", "fast_fields")


@dataclass
class ClientProfile:
    """JSON-совместимый профиль активности клиента."""

    client_id: str
    segment: str = "ЮР"                       # ФИЗ | ЮР | ИП
    profile_version: str = SCHEMA_VERSION
    last_updated_at: str = ""                 # дата последней актуализации (медл. часть)
    updated_in_stream_at: str = ""            # дата последнего потокового обновления

    # --- медленно меняющиеся ---
    monthly_turnover_avg: float = 0.0
    avg_operation_amount: float = 0.0
    typical_channel: str = "БЕЗНАЛ"           # НАЛИЧ | БЕЗНАЛ | МЕЖДУНАРОД
    operation_code_distribution: Dict[str, float] = field(default_factory=dict)
    operations_per_day_avg: float = 0.0
    operations_per_week_avg: float = 0.0
    hour_histogram: Dict[str, float] = field(default_factory=dict)
    weekday_histogram: Dict[str, float] = field(default_factory=dict)
    counterparties_weights: Dict[str, float] = field(default_factory=dict)
    tax_share: float = 0.0                    # доля налогов/взносов в обороте по расходам
    declared_activity: str = ""
    registration_age_days: int = -1
    authorized_capital_rub: float = -1.0

    # --- флаги из внешних источников (обновляются по мере поставки списков) ---
    in_cb_warning_list: bool = False          # предупредительный список Банка России
    in_rospf_sanction_list: bool = False      # Перечень Росфинмониторинга (адрес/ФИО)
    nonresident: bool = False
    ft_indicator_hit: bool = False            # индикаторы ФТ уполномоченного органа
    dormancy_flag_90d: bool = False

    # --- быстро меняющиеся (поток) ---
    inflow_sum_1d: float = 0.0
    outflow_sum_1d: float = 0.0
    cash_out_1d: float = 0.0
    distinct_senders_1d: int = 0
    distinct_payees_1d: int = 0
    payouts_to_individuals_count_1d: int = 0
    cash_share_week: float = 0.0
    last_operation_at: str = ""
    operations_today: int = 0
    dormant_days: int = 0

    # служебное окно суток для корректного сброса быстрых счётчиков
    _window_date: str = ""
    _senders_1d: set = field(default_factory=set)
    _payees_1d: set = field(default_factory=set)
    _week_cash: float = 0.0
    _week_turnover: float = 0.0
    _week_events: Deque = field(default_factory=deque)

    # ------------------------------------------------------------------ поток
    def apply(self, op: Dict[str, Any], now: Optional[datetime] = None) -> None:
        """Обновить быстрые поля по операции из потока."""
        now = now or datetime.now(timezone.utc)
        op_dt = _parse_iso(op.get("timestamp") or _iso(now))
        day = op_dt.date().isoformat()
        if day != self._window_date:
            self._roll_window(day)
        amount = float(op.get("amount") or 0.0)
        direction = (op.get("direction") or "OUT").upper()
        cash = bool(op.get("cash_form"))
        cp = op.get("counterparty_id") or ""

        self.operations_today += 1
        self.last_operation_at = op.get("timestamp") or self.last_operation_at
        self.dormant_days = 0
        if direction == "IN":
            self.inflow_sum_1d += amount
            if cp:
                self._senders_1d.add(cp)
            self.distinct_senders_1d = len(self._senders_1d)
        else:
            self.outflow_sum_1d += amount
            if cp:
                self._payees_1d.add(cp)
            self.distinct_payees_1d = len(self._payees_1d)
            if op.get("counterparty_segment") == "ФИЗ":
                self.payouts_to_individuals_count_1d += 1
        if cash and direction == "OUT":
            self.cash_out_1d += amount

        self._prune_week(now)
        self._week_events.append((op_dt, amount, cash))
        self._week_turnover += amount
        if cash:
            self._week_cash += amount
        self.cash_share_week = (self._week_cash / self._week_turnover) if self._week_turnover else 0.0
        self.updated_in_stream_at = _iso(now)

    def _roll_window(self, day: str) -> None:
        self._window_date = day
        self.inflow_sum_1d = 0.0
        self.outflow_sum_1d = 0.0
        self.cash_out_1d = 0.0
        self.distinct_senders_1d = 0
        self.distinct_payees_1d = 0
        self.payouts_to_individuals_count_1d = 0
        self.operations_today = 0
        self._senders_1d = set()
        self._payees_1d = set()
        if self.last_operation_at:
            last = _parse_iso(self.last_operation_at)
            self.dormant_days = max(0, (datetime.fromisoformat(day + "T00:00:00+00:00").date()
                                        - last.date()).days)
        self.dormancy_flag_90d = self.dormant_days >= 90 or self.dormancy_flag_90d

    def _prune_week(self, now: datetime) -> None:
        cutoff = now - timedelta(days=7)
        while self._week_events and self._week_events[0][0] < cutoff:
            _, amount, cash = self._week_events.popleft()
            self._week_turnover -= amount
            if cash:
                self._week_cash -= amount
        self._week_turnover = max(0.0, self._week_turnover)
        self._week_cash = max(0.0, self._week_cash)

    # ------------------------------------------------------- суточный батч
    def run_daily_batch(self, day_ops: List[Dict[str, Any]], as_of: str) -> None:
        """Пересчёт медленно меняющихся полей (вызывается 1 раз в сутки)."""
        amounts = [float(o.get("amount") or 0.0) for o in day_ops]
        total = sum(amounts)
        n = len(day_ops)
        self.monthly_turnover_avg = round(self.monthly_turnover_avg * 0.9 + total * 30 * 0.1, 2)
        self.avg_operation_amount = round(total / n, 2) if n else self.avg_operation_amount
        self.operations_per_day_avg = round(self.operations_per_day_avg * 0.8 + n * 0.2, 2)
        self.operations_per_week_avg = round(self.operations_per_day_avg * 5, 2)

        codes: Dict[str, int] = defaultdict(int)
        hours: Dict[str, int] = defaultdict(int)
        weekdays: Dict[str, int] = defaultdict(int)
        cps: Dict[str, float] = defaultdict(float)
        cash_total = 0.0
        intl_total = 0.0
        for o in day_ops:
            codes[str(o.get("operation_code") or "0000")] += 1
            dt = _parse_iso(o.get("timestamp") or as_of)
            hours[str(dt.hour)] += 1
            weekdays[str(dt.weekday())] += 1
            cp = o.get("counterparty_id")
            if cp:
                cps[cp] += float(o.get("amount") or 0.0)
            if o.get("cash_form"):
                cash_total += float(o.get("amount") or 0.0)
            if o.get("counterparty_country") not in (None, "", "RU"):
                intl_total += float(o.get("amount") or 0.0)
        if n:
            self.operation_code_distribution = {k: round(v / n, 4) for k, v in sorted(codes.items())}
            self.hour_histogram = {k: round(v / n, 4) for k, v in sorted(hours.items())}
            self.weekday_histogram = {k: round(v / n, 4) for k, v in sorted(weekdays.items())}
        tot_cp = sum(cps.values())
        if tot_cp:
            self.counterparties_weights = {k: round(v / tot_cp, 4)
                                           for k, v in sorted(cps.items(), key=lambda x: -x[1])[:20]}
        if total:
            if intl_total / total >= 0.3:
                self.typical_channel = "МЕЖДУНАРОД"
            elif cash_total / total >= 0.3:
                self.typical_channel = "НАЛИЧ"
            else:
                self.typical_channel = "БЕЗНАЛ"
        self.last_updated_at = as_of

    # ------------------------------------------------------------- сериализация
    def to_json_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d.pop("_window_date", None)
        d.pop("_senders_1d", None)
        d.pop("_payees_1d", None)
        d.pop("_week_cash", None)
        d.pop("_week_turnover", None)
        d.pop("_week_events", None)
        d["slow_fields"] = list(SLOW_FIELDS)
        d["fast_fields"] = list(FAST_FIELDS)
        return d

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_json_dict(), ensure_ascii=False, indent=indent)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s: str) -> datetime:
    t = s.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)
