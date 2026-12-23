# -*- coding: utf-8 -*-
"""Скоринг-модель (вероятностная оценка нетипичности операции).

Ограничения, закреплённые в проектировании (см. проектный документ):

* модель применяется ТОЛЬКО к операциям, не попавшим ни под одно правило;
* результат — вероятность p ∈ [0, 1], а не статус;
* модель не может присвоить статус "подозрительная операция" и не формирует ФЭС;
  она ставит операцию в очередь Q-HUMAN (p >= 0.75) или на отложенный пересмотр
  (0.60 <= p < 0.75);
* при p >= 0.90 операция эскалируется с пометкой conflict=true, если правила её
  не подтвердили.

Веса фиксированные (экспертные), модель не обучается на потоке — это осознанное
проектное решение: воспроизводимость и объяснимость для уполномоченного лица.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict

MODEL_ID = "fan-cashout-lr-1.0"
MODEL_VERSION = "1.0.0"

# пороги маршрутизации (зафиксированы в проекте очередей)
Q_HUMAN_THRESHOLD = 0.75
REVIEW_LATER_THRESHOLD = 0.60
CONFLICT_THRESHOLD = 0.90

# экспертные веса логистической модели: ln-шансы
WEIGHTS: Dict[str, float] = {
    "b": -2.30,                       # свободный член
    "fan_senders": 0.45,              # log(число разных плательщиков за день)
    "cash_ratio": 2.10,               # доля снятых наличных за 24 ч
    "cash_share_week": 1.20,          # доля наличных в недельном обороте
    "inflow_vs_baseline": 0.55,       # log10(приход за день / типовой дневной оборот)
    "small_amount_pattern": 0.40,     # суммы стабильно ниже 600 тыс. руб.
    "night_activity": 0.35,           # доля операций вне 09:00–18:00
    "new_client": 0.50,               # клиент на обслуживании < 90 дней
    "dormant_wakeup": 0.60,           # "спящий" счёт ожил
    "counterparty_diversity": 0.30,   # много новых контрагентов
    "individual_payouts": 0.45,       # выплаты физлицам от юрлица
    "nonresident": 0.25,              # нерезидентность
}


@dataclass
class Score:
    probability: float
    features: Dict[str, float]
    model_id: str = MODEL_ID
    model_version: str = MODEL_VERSION

    @property
    def route(self) -> str:
        if self.probability >= Q_HUMAN_THRESHOLD:
            return "Q-HUMAN"
        if self.probability >= REVIEW_LATER_THRESHOLD:
            return "REVIEW_LATER"
        return "CLEAR"


def _logistic(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-z))


def score_operation(op: Dict[str, Any], prof) -> Score:
    """Расчёт вероятности нетипичности операции. Только для операций без правил."""
    def num(key: str, default: float = 0.0, from_prof: str = "") -> float:
        v = op.get(key)
        if v in (None, ""):
            if prof is not None and from_prof:
                v = getattr(prof, from_prof, default)
            else:
                v = default
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    senders = max(num("distinct_senders_1d", 0, "distinct_senders_1d"), 0) + 1
    inflow = num("inflow_sum_1d", 0, "inflow_sum_1d")
    baseline = (getattr(prof, "monthly_turnover_avg", 0.0) / 20.0) if prof else 0.0
    baseline = max(baseline, 1.0)
    hour = 12
    ts = (op.get("timestamp") or "")
    if len(ts) >= 13 and ts[11:13].isdigit():
        hour = int(ts[11:13])

    feats = {
        "fan_senders": math.log(senders),
        "cash_ratio": min(max(num("cash_out_24h_ratio"), 0.0), 1.0),
        "cash_share_week": min(max(num("cash_share_week", 0, "cash_share_week"), 0.0), 1.0),
        "inflow_vs_baseline": math.log10(max(inflow / baseline, 1.0)),
        "small_amount_pattern": 1.0 if 0 < num("amount") <= 600_000 else 0.0,
        "night_activity": 1.0 if (hour < 9 or hour >= 18) else 0.0,
        "new_client": 1.0 if 0 <= num("registration_age_days", -1, "registration_age_days") < 90 else 0.0,
        "dormant_wakeup": 1.0 if (num("dormant_90d", 0) or (prof and getattr(prof, "dormancy_flag_90d", False))) else 0.0,
        "counterparty_diversity": min(num("new_counterparties_30d") / 10.0, 1.0),
        "individual_payouts": min(num("payouts_to_individuals_share"), 1.0),
        "nonresident": 1.0 if str(op.get("nonresident", "")).lower() in ("true", "1", "да") else 0.0,
    }
    z = WEIGHTS["b"] + sum(WEIGHTS[k] * v for k, v in feats.items())
    p = round(min(max(_logistic(z), 0.0), 1.0), 4)
    return Score(probability=p, features=feats)
