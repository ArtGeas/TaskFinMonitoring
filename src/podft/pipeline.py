# -*- coding: utf-8 -*-
"""Конвейер подсистемы детектирования: приём → ФЛК → правила → модель → человек.

Диаграмма состояний операции:

    NEW -> FLK_CHECK -> RULE_CHECK -> MODEL_SCORE -> HUMAN_REVIEW
        -> STATUS(SUSPICIOUS | CLEAR) -> FEEDBACK

Правила переходов (проектный документ, раздел "Разграничение решений"):

* FLK_CHECK: FAIL -> REJECTED (дальше не идёт); ESCALATE -> сразу HUMAN_REVIEW;
* RULE_CHECK: хотя бы одно правило -> необычная операция, в Q-RULE, в HUMAN_REVIEW;
* MODEL_SCORE: применяется только если ни одно правило не сработало;
  p >= 0.75 -> HUMAN_REVIEW; 0.60 <= p < 0.75 -> REVIEW_LATER; иначе -> CLEAR;
* статус SUSPICIOUS и решение о ФЭС присваивает только человек (источник решения —
  HUMAN); автоматическая отправка ФЭС запрещена.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .features import KO, features_for_subject
from .metrics import compute_metrics
from .model import CONFLICT_THRESHOLD, REVIEW_LATER_THRESHOLD, Q_HUMAN_THRESHOLD, score_operation
from .profile import ClientProfile
from .queues import Q_HUMAN, Q_MODEL, Q_RULE, QueueSet
from .rules_engine import evaluate_rules, mandatory_control_flags
from .validator import DuplicateStore, business_logic, load_schema, validate_message

NEW = "NEW"
FLK_CHECK = "FLK_CHECK"
RULE_CHECK = "RULE_CHECK"
MODEL_SCORE = "MODEL_SCORE"
HUMAN_REVIEW = "HUMAN_REVIEW"
SUSPICIOUS = "SUSPICIOUS"
CLEAR = "CLEAR"
REJECTED = "REJECTED"
REVIEW_LATER = "REVIEW_LATER"
FEEDBACK = "FEEDBACK"

# поля сообщения, собираемого из CSV строки: имя столбца -> поле сообщения
RICH_COLUMNS = [
    "operation_id", "timestamp", "amount", "currency", "client_id", "client_segment",
    "source", "risk_score", "rule_code", "operation_code", "direction", "cash_form",
    "counterparty_in_sanctions_list", "counterparty_in_cb_warning_list", "real_estate_flag",
]
DERIVED_FIELDS = [
    "distinct_senders_1d", "inflow_sum_1d", "cash_out_24h_ratio", "wage_payment",
    "market_price_ratio", "budget_source", "transit_character", "dormant_90d",
    "outflow_other_bank_same_day", "outflow_lag_days", "tax_share", "no_hoz_operations",
    "purpose_match_share", "corporate_card", "cash_share_week", "corporate_cards_count",
    "single_cash_amount_ceiling_hit", "end_of_day_withdrawal", "counterparty_transit_flags",
    "counterparty_type", "cash_compensation_suspect", "channel", "economic_basis",
    "inflow_from_legal_entity", "purpose", "scrap_cash_share", "cash_out_1d",
    "payouts_to_individuals_count_30d", "payouts_to_individuals_share", "registration_age_days",
    "authorized_capital_rub", "rospf_list_hit", "ft_indicator_hit", "client_in_cb_warning_list",
    "lease_finished", "transferee_is_third_party", "nonresident_party", "sim_used_by_third_party",
    "document_code", "document_purpose", "same_payee_ops_today", "same_payee_sum_today",
    "new_counterparties_30d", "nonresident", "counterparty_id", "counterparty_segment",
    "monthly_turnover_avg", "econ_sense_missing", "agreement_mismatch",
]
# expected_action / expected_status / test_case_id / note / extra — служебные столбцы
# датасета, в сообщение контракта НЕ попадают (кроем additionalProperties=false).

BOOL_FIELDS = {"cash_form", "counterparty_in_sanctions_list", "counterparty_in_cb_warning_list",
               "real_estate_flag", "wage_payment", "budget_source", "transit_character",
               "dormant_90d", "outflow_other_bank_same_day", "no_hoz_operations",
               "corporate_card", "end_of_day_withdrawal", "counterparty_transit_flags",
               "cash_compensation_suspect", "inflow_from_legal_entity", "rospf_list_hit",
               "ft_indicator_hit", "client_in_cb_warning_list", "lease_finished",
               "transferee_is_third_party", "nonresident_party", "sim_used_by_third_party",
               "econ_sense_missing", "agreement_mismatch"}
INT_FIELDS = {"distinct_senders_1d", "corporate_cards_count", "single_cash_amount_ceiling_hit",
              "payouts_to_individuals_count_30d", "registration_age_days",
              "same_payee_ops_today", "new_counterparties_30d"}
FLOAT_FIELDS = {"risk_score", "market_price_ratio", "inflow_sum_1d", "cash_out_24h_ratio",
                "outflow_lag_days", "tax_share", "purpose_match_share", "cash_share_week",
                "cash_out_1d", "scrap_cash_share", "payouts_to_individuals_share",
                "authorized_capital_rub", "same_payee_sum_today", "monthly_turnover_avg"}
STR_FIELDS = {"counterparty_type", "channel", "economic_basis", "purpose", "document_code",
              "document_purpose", "nonresident", "counterparty_id", "counterparty_segment"}


def _to_bool(text: str) -> bool:
    return text.strip().lower() in ("true", "1", "да", "y", "yes")


def build_message(row: Dict[str, str]) -> Tuple[Dict[str, Any], Optional[str]]:
    """Собрать сообщение контракта из строки CSV. Возвращает (message, raw_amount)."""
    msg: Dict[str, Any] = {}
    raw_amount: Optional[str] = None
    for col in RICH_COLUMNS + DERIVED_FIELDS:
        if col not in row or row[col] is None:
            continue
        text = row[col]
        if text == "" and col not in ("amount",):
            continue
        if text == "__OMIT__":
            continue
        if col == "amount":
            raw_amount = text
            if text.startswith("str:"):          # намеренно строковое значение для теста
                msg["amount"] = text[4:]
            else:
                try:
                    msg["amount"] = float(text)
                except ValueError:
                    msg["amount"] = text
        elif col in BOOL_FIELDS:
            msg[col] = _to_bool(text)
        elif col in INT_FIELDS:
            try:
                msg[col] = int(float(text))
            except ValueError:
                msg[col] = text
        elif col in FLOAT_FIELDS:
            try:
                msg[col] = float(text)
            except ValueError:
                msg[col] = text
        else:
            msg[col] = text
    if row.get("extra"):                       # намеренно лишнее поле для теста схемы
        msg["extra"] = row["extra"]
    return msg, raw_amount


class Pipeline:
    def __init__(self, subject: str = KO, now: Optional[datetime] = None,
                 ingest_lag_minutes: int = 3):
        self.subject = subject
        self.now = now or datetime.now(timezone.utc)
        # задержка обнаружения при разборе исторической ленты: метка срабатывания
        # = метка операции + lag (иначе метрика времени до срабатывания теряет смысл)
        self.ingest_lag = timedelta(minutes=ingest_lag_minutes)
        self.queues = QueueSet(now=self.now)
        self.duplicates = DuplicateStore()
        self.profiles: Dict[str, ClientProfile] = {}
        self.results: List[Dict[str, Any]] = []
        self.decisions: List[Dict[str, Any]] = []
        self.schema = None                       # загружается лениво (живой maximum)

    def _hit_at(self, msg: Dict[str, Any]) -> str:
        from .validator import parse_ts
        ts = parse_ts(str(msg.get("timestamp") or ""))
        base = (ts + self.ingest_lag) if ts else self.now
        return base.strftime("%Y-%m-%dT%H:%M:%SZ")

    # ------------------------------------------------------------------ профиль
    def profile_for(self, client_id: str, segment: str,
                    monthly_turnover_avg: float = 0.0,
                    registration_age_days: int = -1) -> ClientProfile:
        """Профиль клиента; базовые значения задаются из источника данных."""
        prof = self.profiles.get(client_id)
        if prof is None:
            prof = ClientProfile(
                client_id=client_id, segment=segment,
                monthly_turnover_avg=monthly_turnover_avg or {
                    "ФИЗ": 150_000.0, "ИП": 800_000.0}.get(segment, 3_000_000.0),
                registration_age_days=registration_age_days)
            self.profiles[client_id] = prof
        return prof

    # ------------------------------------------------------------- обработка
    def process_message(self, msg: Dict[str, Any], raw_amount: Optional[str] = None,
                        expected_action: str = "", expected_status: str = "") -> Dict[str, Any]:
        rec: Dict[str, Any] = {
            "operation_id": msg.get("operation_id", ""),
            "state": NEW, "segment": msg.get("client_segment", ""),
            "timestamp": msg.get("timestamp", ""), "hit_at": "",
            "rule_codes": [], "risk_score": None, "conflict": False,
            "queue": "", "final_status": "", "flags": {}, "errors": [],
            "flk_result": "", "escalations": [],
        }
        # 1. ФЛК ------------------------------------------------------------
        rec["state"] = FLK_CHECK
        verdict = validate_message(msg, self.subject, self.duplicates, raw_amount, self.schema)
        rec["flk_result"] = verdict["verdict"]
        rec["errors"] = verdict["errors"]
        if verdict["verdict"] == "FAIL":
            rec["state"] = REJECTED
            rec["final_status"] = "REJECTED"
            rec["action"] = "FAIL"
            self.results.append(rec)
            return rec

        # 2. Правила ---------------------------------------------------------
        rec["state"] = RULE_CHECK
        prof = self.profile_for(str(msg.get("client_id")), str(msg.get("client_segment")),
                                float(msg.get("monthly_turnover_avg") or 0.0),
                                int(msg.get("registration_age_days") or -1))
        prof.apply(msg, self.now)
        ctx = {"subject": self.subject}
        hit = evaluate_rules(msg, prof, ctx)
        rec["rule_codes"] = hit.codes
        flags = mandatory_control_flags(msg, self.subject)
        rec["flags"] = flags
        biz = business_logic(msg, self.subject, hit.codes, msg.get("risk_score"), flags)

        if hit.codes:
            # правило подтверждено: приоритет по коду группы (22 — высший)
            rec["hit_at"] = self._hit_at(msg)
            qmsg = self.queues.put(Q_RULE, rec["operation_id"], hit.priority,
                                   {"rule_codes": hit.codes, "flags": flags})
            rec["queue"] = Q_RULE
            rec["state"] = HUMAN_REVIEW
            rec["final_status"] = "UNUSUAL_PENDING_REVIEW"
            rec["action"] = "PASS"
            self.decisions.append({**rec, "source": "RULE", "detected_at": rec["hit_at"]})
            self.results.append(rec)
            return rec

        # 3. Модель (только если ни одного правила) --------------------------
        rec["state"] = MODEL_SCORE
        score = score_operation(msg, prof)
        rec["risk_score"] = score.probability
        rec["hit_at"] = self._hit_at(msg)
        conflict = score.probability >= CONFLICT_THRESHOLD
        rec["conflict"] = conflict
        if score.probability >= Q_HUMAN_THRESHOLD or conflict:
            self.queues.put(Q_HUMAN, rec["operation_id"], 2 if conflict else 3,
                            {"risk_score": score.probability, "route": score.route,
                             "conflict": conflict, "origin": "Q-MODEL"})
            rec["queue"] = Q_HUMAN
            rec["state"] = HUMAN_REVIEW
            rec["final_status"] = "PENDING_HUMAN"
        elif score.probability >= REVIEW_LATER_THRESHOLD:
            self.queues.put(Q_MODEL, rec["operation_id"], 6,
                            {"risk_score": score.probability, "route": "REVIEW_LATER"})
            rec["queue"] = Q_MODEL
            rec["final_status"] = REVIEW_LATER
        else:
            rec["final_status"] = CLEAR

        # эскалации бизнес-уровня (санкции, обязательный контроль, пороги)
        if biz["escalate"] and rec["final_status"] != HUMAN_REVIEW:
            self.queues.put(Q_HUMAN, rec["operation_id"], 1 if any(
                "SANCTIONS" in e for e in biz["escalations"]) else 4,
                {"origin": "BIZ", "escalations": biz["escalations"]})
            rec["queue"] = rec["queue"] or Q_HUMAN
            rec["escalations"] = biz["escalations"]
            rec["state"] = HUMAN_REVIEW
            rec["final_status"] = "PENDING_HUMAN"
        else:
            rec["escalations"] = biz["escalations"]

        rec["action"] = "ESCALATE" if rec.get("queue") == Q_HUMAN else "PASS"
        self.decisions.append({**rec, "source": "MODEL", "detected_at": rec["hit_at"]})
        self.results.append(rec)
        return rec

    # ----------------------------------------------------- решение человека
    def human_decision(self, operation_id: str, status: str, decided_by: str,
                       fes_sent_at: str = "") -> Optional[Dict[str, Any]]:
        """Фиксация решения уполномоченного лица. Только здесь появляется
        статус SUSPICIOUS и основание для направления ФЭС."""
        status = status.upper()
        assert status in (SUSPICIOUS, CLEAR), "человек принимает решение SUSPICIOUS|CLEAR"
        for d in self.decisions:
            if d["operation_id"] == operation_id:
                d["final_status"] = status
                d["decided_by"] = decided_by
                d["decision_source"] = "HUMAN"
                if fes_sent_at:
                    d["fes_sent_at"] = fes_sent_at
                d["state"] = FEEDBACK
                return d
        return None

    # ------------------------------------------------------------- датасеты
    def run_rich_csv(self, path: str) -> Dict[str, Any]:
        stats = {"total": 0, "PASS": 0, "FAIL": 0, "by_status": {}, "mismatch": []}
        with open(path, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                stats["total"] += 1
                msg, raw_amount = build_message(row)
                rec = self.process_message(msg, raw_amount,
                                           row.get("expected_action", ""),
                                           row.get("expected_status", ""))
                exp_action = (row.get("expected_action") or "").strip().upper()
                got_action = rec.get("action", "")
                stats[got_action] = stats.get(got_action, 0) + 1
                if exp_action and exp_action != got_action:
                    stats["mismatch"].append({"operation_id": rec["operation_id"],
                                              "expected": exp_action, "got": got_action,
                                              "errors": rec["errors"][:1]})
                exp_status = (row.get("expected_status") or "").strip().upper()
                if exp_status:
                    ok = self._status_matches(exp_status, rec)
                    stats["by_status"][exp_status] = stats["by_status"].get(exp_status, 0) + (1 if ok else 0)
                    if not ok:
                        stats["mismatch"].append({"operation_id": rec["operation_id"],
                                                  "expected_status": exp_status,
                                                  "got_status": rec["final_status"]})
        return stats

    @staticmethod
    def _status_matches(expected: str, rec: Dict[str, Any]) -> bool:
        got = (rec["final_status"] or "").upper()
        if expected == "REJECTED":
            return got == "REJECTED"
        if expected == "CLEAR":
            return got in ("CLEAR", "REVIEW_LATER")
        if expected in ("UNUSUAL", "RULE"):
            return got in ("UNUSUAL_PENDING_REVIEW", "SUSPICIOUS") or bool(rec["rule_codes"])
        if expected in ("PENDING_HUMAN", "ESCALATE"):
            return got in ("PENDING_HUMAN", "UNUSUAL_PENDING_REVIEW", "SUSPICIOUS") \
                or rec["queue"] == Q_HUMAN or bool(rec["escalations"])
        if expected == "REVIEW_LATER":
            return got == "REVIEW_LATER"
        return got == expected

    # --------------------------------------------------------------- метрики
    def metrics(self) -> Dict[str, Any]:
        from .rules_engine import RULES  # локальный импорт: избегаем цикла при загрузке
        implemented = set()
        for fn in RULES:
            doc = (fn.__doc__ or "").strip()
            code = doc.split(" ", 1)[0].split("/")[0]
            if code.isdigit():
                implemented.add(code)
        m = compute_metrics(self.decisions)
        m["implemented_rule_codes"] = sorted(implemented)
        # покрытие перечня: доля кодов, применимых периметру субъекта, для которых
        # реализовано правило либо к которым может примениться модель
        applicable = [f.code for f in features_for_subject(self.subject)]
        covered = [c for c in applicable if c in implemented]
        m["applicable_codes_for_subject"] = len(applicable)
        m["coverage_ratio"] = round(len(covered) / len(applicable), 4) if applicable else None
        m["codes_without_signal"] = [c for c in applicable if c not in implemented]
        return m

    def dump_results(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"results": self.results, "queues": self.queues.depth(),
                       "metrics": self.metrics()}, fh, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------- #
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Конвейер детектирования нетипичных операций")
    ap.add_argument("--dataset", required=True, help="путь к CSV датасета (богатый формат)")
    ap.add_argument("--subject", default=KO, help="периметр субъекта 115-ФЗ")
    ap.add_argument("--out", default="", help="файл JSON с результатами")
    args = ap.parse_args(argv)

    pl = Pipeline(subject=args.subject)
    pl.schema = load_schema()
    stats = pl.run_rich_csv(args.dataset)
    print(json.dumps({"dataset": os.path.basename(args.dataset),
                      "total": stats["total"], "PASS": stats.get("PASS", 0),
                      "FAIL": stats.get("FAIL", 0),
                      "by_expected_status": stats["by_status"],
                      "mismatches": stats["mismatch"][:10],
                      "mismatch_total": len(stats["mismatch"]),
                      "queues": pl.queues.depth(),
                      "metrics": pl.metrics()}, ensure_ascii=False, indent=2))
    if args.out:
        pl.dump_results(args.out)
    return 0 if not stats["mismatch"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
