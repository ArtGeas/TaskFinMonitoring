# -*- coding: utf-8 -*-
"""Метрики подсистемы детектирования.

Две части:
1) METRIC_CATALOG — каталог метрик (название, формула, единица, период, порог тревоги),
   используется в проектном документе;
2) compute_metrics(...) — расчёт по журналу решений конвейера.

Запись журнала решений (decision log) обязательна: решение уполномоченного лица
фиксируется подписью и является источником истины для precision/recall
(пункт 9 статьи 7 Федерального закона от 07.08.2001 N 115-ФЗ).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

METRIC_CATALOG: List[Dict[str, str]] = [
    {
        "name": "Точность по коду признака (precision)",
        "formula": "TP(code) / (TP(code) + FP(code)), где TP — код подтверждён решением "
                   "уполномоченного лица (SUSPICIOUS/ФЭС), FP — код снят решением (CLEAR)",
        "unit": "доля, 0–1", "period": "месяц", "alert": "< 0,30 — пересмотр порога правила",
    },
    {
        "name": "Полнота по коду признака (recall)",
        "formula": "TP(code) / всех операций, признанных подозрительными с этим кодом "
                   "по итогам ручной разметки (выборка Q-HUMAN)",
        "unit": "доля, 0–1", "period": "квартал", "alert": "< 0,80 — доработка условия правила",
    },
    {
        "name": "Доля эскалаций в Q-HUMAN",
        "formula": "|Q-HUMAN| / |все сработавшие операции|",
        "unit": "доля, 0–1", "period": "сутки", "alert": "> 0,15 — перегруз аналитиков",
    },
    {
        "name": "Среднее время от операции до срабатывания",
        "formula": "mean(hit_at - operation.timestamp)",
        "unit": "минуты", "period": "сутки", "alert": "> 30 мин для группы 22, > 120 мин иначе",
    },
    {
        "name": "Доля ложных срабатываний по сегменту",
        "formula": "FP(segment) / сработавших(segment), сегменты: ФИЗ, ЮР, ИП",
        "unit": "доля, 0–1", "period": "месяц", "alert": "> 0,60 в сегменте — калибровка",
    },
    {
        "name": "Покрытие перечня признаков",
        "formula": "число кодов, для которых работает правило или модель / число кодов "
                   "перечня, применимых периметру субъекта",
        "unit": "процент", "period": "квартал", "alert": "< 100% для групп 11–22",
    },
    {
        "name": "Доля ФЭС, направленных позже 3 рабочих дней",
        "formula": "|ФЭС: sent_at - detected_at > 3 раб. дня| / |все ФЭС|",
        "unit": "доля, 0–1", "period": "месяц", "alert": "> 0 — нарушение п. 9 ст. 7 N 115-ФЗ",
    },
    {
        "name": "Отклонено на форматно-логическом контроле",
        "formula": "|FAIL| / |принятых сообщений|",
        "unit": "доля, 0–1", "period": "сутки", "alert": "> 0,05 — дефект источника данных",
    },
    {
        "name": "Конфликты правила и модели",
        "formula": "|операций с conflict=true| / |оценённых моделью|",
        "unit": "доля, 0–1", "period": "неделя", "alert": "> 0,20 — расхождение весов и правил",
    },
]


def _parse(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _workdays_between(a: datetime, b: datetime) -> float:
    """Грубый подсчёт рабочих дней (суббота/воскресенье не считаются)."""
    if b < a:
        return 0.0
    days, cur = 0, a.date()
    end = b.date()
    while cur < end:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            days += 1
    return float(days)


def compute_metrics(decisions: List[Dict[str, Any]],
                    subject_codes: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Расчёт метрик по журналу решений.

    Запись журнала: operation_id, code(s), source, risk_score, segment,
    hit_at, timestamp, final_status (SUSPICIOUS|CLEAR|PENDING), fea_sent_at,
    detected_at, conflict, flk_result.
    """
    out: Dict[str, Any] = {}
    total = len(decisions) or 1

    # --- precision / recall по кодам -----------------------------------------
    tp = defaultdict(int)
    fp = defaultdict(int)
    for d in decisions:
        status = (d.get("final_status") or "").upper()
        if status not in ("SUSPICIOUS", "CLEAR"):
            continue
        for code in d.get("rule_codes") or []:
            if status == "SUSPICIOUS":
                tp[code] += 1
            else:
                fp[code] += 1
    per_code = {}
    for code in sorted(set(tp) | set(fp)):
        prec = tp[code] / (tp[code] + fp[code]) if (tp[code] + fp[code]) else None
        per_code[code] = {"tp": tp[code], "fp": fp[code],
                          "precision": round(prec, 4) if prec is not None else None}
    out["precision_by_code"] = per_code

    # --- доля эскалаций в Q-HUMAN --------------------------------------------
    esc = sum(1 for d in decisions if d.get("queue") == "Q-HUMAN")
    fired = sum(1 for d in decisions if d.get("rule_codes") or d.get("risk_score") is not None)
    out["escalation_share"] = round(esc / fired, 4) if fired else 0.0

    # --- среднее время до срабатывания ---------------------------------------
    lats, lats_ft = [], []
    for d in decisions:
        t0, t1 = _parse(d.get("timestamp")), _parse(d.get("hit_at"))
        if t0 and t1 and t1 >= t0:
            minutes = (t1 - t0).total_seconds() / 60.0
            lats.append(minutes)
            if any(str(c).startswith("22") for c in (d.get("rule_codes") or [])):
                lats_ft.append(minutes)
    out["avg_detect_minutes"] = round(sum(lats) / len(lats), 2) if lats else None
    out["avg_detect_minutes_group22"] = round(sum(lats_ft) / len(lats_ft), 2) if lats_ft else None

    # --- FP по сегментам ------------------------------------------------------
    seg_tot, seg_fp = defaultdict(int), defaultdict(int)
    for d in decisions:
        if not (d.get("rule_codes") or d.get("risk_score")):
            continue
        seg = d.get("segment") or "?"
        seg_tot[seg] += 1
        if (d.get("final_status") or "").upper() == "CLEAR" and d.get("queue") == "Q-HUMAN":
            seg_fp[seg] += 1
    out["false_positive_by_segment"] = {
        s: round(seg_fp[s] / seg_tot[s], 4) for s in seg_tot if seg_tot[s]
    }

    # --- покрытие перечня -----------------------------------------------------
    if subject_codes:
        covered = set()
        for d in decisions:
            covered.update(str(c) for c in (d.get("rule_codes") or []))
        codes = list(subject_codes)
        out["coverage_ratio"] = round(len([c for c in codes if c in covered]) / len(codes), 4) \
            if codes else None
        out["codes_without_signal"] = [c for c in codes if c not in covered]

    # --- просрочка направления ФЭС (> 3 рабочих дней) -------------------------
    fes = [d for d in decisions if d.get("fea_sent_at") or d.get("fes_sent_at")]
    late = 0
    for d in fes:
        sent = _parse(d.get("fea_sent_at") or d.get("fes_sent_at"))
        det = _parse(d.get("detected_at") or d.get("hit_at"))
        if sent and det and _workdays_between(det, sent) > 3:
            late += 1
    out["fes_total"] = len(fes)
    out["fes_late_share"] = round(late / len(fes), 4) if fes else 0.0

    # --- ФЛК и конфликты ------------------------------------------------------
    fails = sum(1 for d in decisions if (d.get("flk_result") or "").upper() == "FAIL")
    out["flk_fail_share"] = round(fails / total, 4)
    scored = [d for d in decisions if d.get("risk_score") is not None]
    conflicts = sum(1 for d in scored if d.get("conflict"))
    out["conflict_share"] = round(conflicts / len(scored), 4) if scored else 0.0
    return out
