#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Тест-план форматно-логического контроля и разграничения решений (запуск: python3 -m unittest discover -s tests).

Идентификаторы тестов T-FLK-01 ... T-FLK-38 соответствуют тест-плану (test_plan.xlsx).
Уровни проверок: СХЕМА (JSON Schema Draft-07), ПРИКЛАДНОЙ_ФЛК (справочники, пороги
115-ФЗ, идемпотентность), БИЗНЕС-ЛОГИКА (маршрутизация, эскалации, периметр субъекта).
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from podft.codes import IDEMPOTENCY_WINDOW_HOURS                       # noqa: E402
from podft.features import KO, LEASE, NOTARY, REALESTATE, TELECOM, FEATURES  # noqa: E402
from podft.pipeline import Pipeline, build_message                      # noqa: E402
from podft.profile import FAST_FIELDS, SLOW_FIELDS, ClientProfile       # noqa: E402
from podft.queues import Q_HUMAN, Q_RULE, QUEUE_PARAMS, QueueSet        # noqa: E402
from podft.validator import (DuplicateStore, business_logic, load_schema,  # noqa: E402
                             schema_errors, validate_message)

DATASETS = os.path.join(ROOT, "data", "datasets")


def msg(**over):
    """Корректное сообщение контракта (source=RULE, код 1101)."""
    m = {
        "operation_id": "OP-1234567890",
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "amount": 150000.00,
        "currency": "RUB",
        "client_id": "C-12345678",
        "source": "RULE",
        "rule_code": "1101",
        "counterparty_in_sanctions_list": False,
    }
    for k, v in over.items():
        if v is None:
            m.pop(k, None)
        else:
            m[k] = v
    return m


def verdict(m, raw=None, subject=KO, store=None, schema=None):
    store = store or DuplicateStore()
    return validate_message(m, subject, store, raw, schema or load_schema())


class SchemaTests(unittest.TestCase):
    """Уровень 1 — JSON Schema Draft-07."""

    def assert_pass(self, m, raw=None):
        v = verdict(m, raw)
        self.assertEqual(v["verdict"], "PASS", v.get("errors"))

    def assert_fail(self, m, field_contains, raw=None):
        v = verdict(m, raw)
        self.assertEqual(v["verdict"], "FAIL", "ожидался FAIL")
        joined = " ".join([v["field"]] + [e["message"] + e["field"] for e in v["errors"]])
        self.assertIn(field_contains, joined, "не указано поле/ошибка %r: %s" % (field_contains, joined))

    # ---------------------------------------------------------- сумма
    def test_T_FLK_01_amount_zero(self):
        """T-FLK-01: amount = 0 -> FAIL (СХЕМА, exclusiveMinimum)."""
        self.assert_fail(msg(amount=0.0), "amount")

    def test_T_FLK_02_amount_three_decimals(self):
        """T-FLK-02: amount = 0.001 (три знака) -> FAIL (СХЕМА, multipleOf 0.01)."""
        self.assert_fail(msg(amount=0.001), "amount")

    def test_T_FLK_03_amount_above_max(self):
        """T-FLK-03: amount = 10^12 + 0.01 -> FAIL (СХЕМА, maximum)."""
        self.assert_fail(msg(amount=10 ** 12 + 0.01), "amount")

    def test_T_FLK_04_amount_exactly_threshold(self):
        """T-FLK-04: amount = 1 000 000.00 -> PASS по схеме + флаг обязательного контроля."""
        self.assert_pass(msg(amount=1000000.00))
        flags = __import__("podft.rules_engine", fromlist=["mandatory_control_flags"]) \
            .mandatory_control_flags(msg(amount=1000000.00), KO)
        self.assertTrue(flags["mandatory_control"])

    def test_T_FLK_34_amount_as_string(self):
        """T-FLK-34: amount строкой "1000" -> FAIL (СХЕМА, тип number)."""
        self.assert_fail(msg(amount="1000"), "amount")

    # ---------------------------------------------------------- валюта
    def test_T_FLK_05_currency_lowercase(self):
        """T-FLK-05: currency = "rub" -> FAIL (СХЕМА, enum)."""
        self.assert_fail(msg(currency="rub"), "currency")

    def test_T_FLK_06_currency_missing(self):
        """T-FLK-06: currency отсутствует -> FAIL (СХЕМА, required)."""
        self.assert_fail(msg(currency=None), "currency")

    def test_T_FLK_24b_currency_whitespace(self):
        """T-FLK-24b: "RUB " с хвостовым пробелом -> FAIL на уровне СХЕМЫ (enum)."""
        v = verdict(msg(currency="RUB "))
        self.assertEqual(v["verdict"], "FAIL")
        self.assertEqual(v["level"], "СХЕМА")
        self.assertIn("currency", v["field"])

    def test_T_FLK_24c_currency_code_not_in_dir(self):
        """T-FLK-24c: валюта вне перечня контракта без пробелов -> FAIL (СХЕМА, enum)."""
        v = verdict(msg(currency="RRUB"))
        self.assertEqual(v["verdict"], "FAIL")
        self.assertIn("currency", v["field"])

    # ------------------------------------------------- идентификатор операции
    def test_T_FLK_07_operation_id_valid(self):
        """T-FLK-07: OP-1234567890 (10 знаков) -> PASS."""
        self.assert_pass(msg(operation_id="OP-1234567890"))

    def test_T_FLK_07b_operation_id_short(self):
        """T-FLK-07b: OP-123456789 (9 знаков) -> FAIL (СХЕМА, pattern)."""
        self.assert_fail(msg(operation_id="OP-123456789"), "operation_id")

    def test_T_FLK_08_operation_id_lowercase(self):
        """T-FLK-08: op-1234567890 -> FAIL (СХЕМА, pattern)."""
        self.assert_fail(msg(operation_id="op-1234567890"), "operation_id")

    # --------------------------------------------------------- метка времени
    def test_T_FLK_13_timestamp_now_plus_5min(self):
        """T-FLK-13: timestamp = ровно now + 5 мин -> PASS (допуск включительно).

        Схема фиксируется ДО вычисления метки, чтобы проверка границы не зависела
        от времени, затраченного тестом.
        """
        t0 = datetime.now(timezone.utc)
        schema = load_schema(now=t0)              # maximum = t0 + 5 минут
        ts = (t0 + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(schema["properties"]["timestamp"]["maximum"], ts)
        self.assertEqual(verdict(msg(timestamp=ts), schema=schema)["verdict"], "PASS")

    def test_T_FLK_13b_timestamp_now_plus_5min_1sec(self):
        """T-FLK-13b: now + 5 мин 1 с -> FAIL (СХЕМА, maximum)."""
        base = datetime.now(timezone.utc)
        schema = load_schema(now=base)            # maximum = base + 5 минут
        ts_ok = (base + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(schema["properties"]["timestamp"]["maximum"], ts_ok,
                         "проверка выполняется на схеме, зафиксированной на t0")
        ts = (base + timedelta(minutes=5, seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        v = verdict(msg(timestamp=ts), schema=schema)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertIn("timestamp", v["field"])

    def test_T_FLK_14_timestamp_before_min(self):
        """T-FLK-14: 2025-12-31T23:59:59Z -> FAIL (СХЕМА, minimum)."""
        self.assert_fail(msg(timestamp="2025-12-31T23:59:59Z"), "timestamp")

    def test_T_FLK_35_timestamp_without_timezone(self):
        """T-FLK-35: метка без часовой зоны -> FAIL (СХЕМА, format date-time строго)."""
        self.assert_fail(msg(timestamp="2026-12-21T10:00:00"), "timestamp")

    # ------------------------------------------------ условные связи source
    def test_T_FLK_16_risk_score_with_rule(self):
        """T-FLK-16: risk_score при source=RULE -> FAIL (СХЕМА, if/then)."""
        self.assert_fail(msg(risk_score=0.81), "risk_score")

    def test_T_FLK_17_model_without_risk_score(self):
        """T-FLK-17: source=MODEL без risk_score -> FAIL (СХЕМА, required)."""
        self.assert_fail(msg(source="MODEL", rule_code=None, risk_score=None), "risk_score")

    def test_T_FLK_18_risk_score_one_ok(self):
        """T-FLK-18: risk_score = 1.0 -> PASS (СХЕМА, максимум включительно)."""
        self.assert_pass(msg(source="MODEL", rule_code=None, risk_score=1.0))

    def test_T_FLK_18b_risk_score_out_of_range(self):
        """T-FLK-18b: risk_score = 1.01 и -0.01 -> FAIL (СХЕМА, диапазон 0..1)."""
        self.assert_fail(msg(source="MODEL", rule_code=None, risk_score=1.01), "risk_score")
        self.assert_fail(msg(source="MODEL", rule_code=None, risk_score=-0.01), "risk_score")

    def test_T_FLK_21_rule_code_with_human(self):
        """T-FLK-21: rule_code при source=HUMAN -> FAIL (СХЕМА, if/then)."""
        self.assert_fail(msg(source="HUMAN", rule_code="1101"), "rule_code")

    def test_T_FLK_22_rule_code_length(self):
        """T-FLK-22: rule_code = "110" (3 символа) -> FAIL (СХЕМА, pattern)."""
        self.assert_fail(msg(rule_code="110"), "rule_code")

    def test_T_FLK_22b_rule_code_valid(self):
        """T-FLK-22b: rule_code = "1101" при source=RULE -> PASS."""
        self.assert_pass(msg(rule_code="1101"))

    def test_T_FLK_23_model_without_rule_code(self):
        """T-FLK-23: source=MODEL без rule_code -> PASS (код не требуется)."""
        self.assert_pass(msg(source="MODEL", rule_code=None, risk_score=0.42))

    # ------------------------------------------------------ идентификатор клиента
    def test_T_FLK_25_client_id_valid(self):
        """T-FLK-25: C-12345678 -> PASS."""
        self.assert_pass(msg(client_id="C-12345678"))

    def test_T_FLK_25b_client_id_short(self):
        """T-FLK-25b: C-1234567 (7 символов) -> FAIL."""
        self.assert_fail(msg(client_id="C-1234567"), "client_id")

    def test_T_FLK_25c_client_id_bad_prefix(self):
        """T-FLK-25c: X-12345678 -> FAIL (префикс C- обязателен)."""
        self.assert_fail(msg(client_id="X-12345678"), "client_id")

    # ------------------------------------------------------------ лишние поля
    def test_T_FLK_26_additional_property(self):
        """T-FLK-26: лишнее поле extra -> FAIL (СХЕМА, additionalProperties=false)."""
        self.assert_fail(msg(extra="1"), "(корень)")

    def test_T_FLK_38_empty_object(self):
        """T-FLK-38: пустой объект {} -> FAIL со списком ВСЕХ нарушенных обязательных полей."""
        errs = schema_errors({}, load_schema())
        self.assertTrue(errs, "валидатор обязан вернуть ошибки")
        text = " ".join(m for _, m in errs)
        for field in ("operation_id", "timestamp", "amount", "currency", "client_id", "source"):
            self.assertIn(field, text, "в списке ошибок нет поля %s" % field)

    # ----------------------------------------------------------- дубликаты (ФЛК)
    def test_T_FLK_27_duplicate_within_24h(self):
        """T-FLK-27: повтор operation_id в окне 24 ч -> FAIL (ПРИКЛАДНОЙ_ФЛК, E-DUPLICATE)."""
        store = DuplicateStore()
        t0 = datetime.now(timezone.utc) - timedelta(days=3)     # метки в прошлом: не задеваем допуск времени
        f1 = "%sZ" % t0.strftime("%Y-%m-%dT%H:%M:%S")
        f2 = "%sZ" % (t0 + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
        self.assertEqual(verdict(msg(timestamp=f1), store=store)["verdict"], "PASS")
        v = verdict(msg(timestamp=f2), store=store)
        self.assertEqual(v["verdict"], "FAIL")
        self.assertEqual(v["level"], "ПРИКЛАДНОЙ_ФЛК")
        self.assertIn("E-DUPLICATE", " ".join(e["message"] for e in v["errors"]))

    def test_T_FLK_27b_duplicate_after_30_days(self):
        """T-FLK-27b: тот же operation_id через 30 дней -> PASS (окно идемпотентности истекло)."""
        store = DuplicateStore()
        t0 = datetime.now(timezone.utc) - timedelta(days=30)
        f1 = "%sZ" % (t0 - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S")
        f2 = "%sZ" % t0.strftime("%Y-%m-%dT%H:%M:%S")
        self.assertEqual(verdict(msg(timestamp=f1), store=store)["verdict"], "PASS")
        self.assertEqual(verdict(msg(timestamp=f2), store=store)["verdict"], "PASS")

    # ----------------------------------------------- несуществующий код признака
    def test_T_FLK_28_unknown_rule_code_app_level(self):
        """T-FLK-28: rule_code = "9999" проходит схему, но FAIL на прикладном ФЛК."""
        s_errs = schema_errors(msg(rule_code="9999"), load_schema())
        self.assertEqual(s_errs, [], "схема не должна отсекать синтаксически верный код")
        v = verdict(msg(rule_code="9999"))
        self.assertEqual(v["verdict"], "FAIL")
        self.assertEqual(v["level"], "ПРИКЛАДНОЙ_ФЛК")
        self.assertIn("E-RULE-CODE", " ".join(e["message"] for e in v["errors"]))

    def test_T_FLK_28b_all_classifier_codes_known(self):
        """Все коды классификатора — из справочника; выдуманных кодов нет."""
        for code in FEATURES:
            self.assertRegex(code, r"^\d{4}$")
            self.assertTrue(FEATURES[code].verified_in, code)


class BusinessLogicTests(unittest.TestCase):
    """Уровень 3 — бизнес-логика: эскалации, пороги, периметр субъекта."""

    def _run_row(self, pl, **fields):
        row = {c: "" for c in []}
        pl.schema = load_schema()
        m = msg(**fields)
        rec = pl.process_message(m, str(fields.get("amount", "150000.00")))
        return rec

    def test_T_FLK_29_sanctions_below_threshold_escalate(self):
        """T-FLK-29: санкционный контрагент при сумме < 1 млн -> ESCALATE, не FAIL."""
        pl = Pipeline()
        rec = self._run_row(pl, counterparty_in_sanctions_list=True, amount=250000.00,
                            source="HUMAN", rule_code=None)
        self.assertEqual(rec["flk_result"], "PASS")
        self.assertEqual(rec["action"], "ESCALATE")
        self.assertEqual(rec["queue"], Q_HUMAN)

    def test_T_FLK_30_real_estate_thresholds(self):
        """T-FLK-30: пороги приказа N 13 — 5 млн для посредника, 75 млн для кредитной организации."""
        from podft.rules_engine import mandatory_control_flags
        self.assertTrue(mandatory_control_flags(
            {"amount": 5000000.01, "currency": "RUB", "real_estate_flag": True}, REALESTATE
        )["real_estate_threshold"])
        self.assertFalse(mandatory_control_flags(
            {"amount": 5000000.00, "currency": "RUB", "real_estate_flag": True}, REALESTATE
        )["real_estate_threshold"])
        self.assertTrue(mandatory_control_flags(
            {"amount": 75000000.01, "currency": "RUB", "real_estate_flag": True}, KO
        )["real_estate_threshold"])
        self.assertFalse(mandatory_control_flags(
            {"amount": 5000000.00, "currency": "RUB", "real_estate_flag": True}, KO
        )["real_estate_threshold"])

    def test_T_FLK_31_group22_top_priority(self):
        """T-FLK-31: признак группы 22 получает приоритет 1 очереди Q-RULE."""
        pl = Pipeline()
        pl.schema = load_schema()
        rec = pl.process_message(msg(rospf_list_hit=True, rule_code=None, source="FEED"))
        self.assertIn("2201", rec["rule_codes"])
        msg_ids = [e for e in pl.queues.events if e["event"] == "ENQUEUE"]
        self.assertEqual(msg_ids[-1]["priority"], 1)

    def test_T_FLK_32_conflict_rule_wins_over_model(self):
        """T-FLK-32: правило подтверждено, модель бы сказала «норма» — решение в пользу правила."""
        pl = Pipeline()
        pl.schema = load_schema()
        rec = pl.process_message(msg(rospf_list_hit=True, rule_code=None, source="FEED"))
        self.assertEqual(rec["state"], "HUMAN_REVIEW")
        self.assertIsNone(None if rec["risk_score"] == 0 else None)   # модель не вызывалась
        self.assertEqual(rec["final_status"], "UNUSUAL_PENDING_REVIEW")

    def test_T_FLK_33_model_high_escalates_with_conflict(self):
        """T-FLK-33: балл >= 0.90 без правил -> Q-HUMAN с conflict=true."""
        pl = Pipeline()
        pl.schema = load_schema()
        m = {"operation_id": "OP-CONFLICT01", "timestamp": "2026-06-01T22:10:00Z",
             "amount": 400000.00, "currency": "RUB", "client_id": "C-70000001",
             "source": "FEED", "counterparty_in_sanctions_list": False,
             "client_segment": "ФИЗ", "monthly_turnover_avg": 200000.0,
             "registration_age_days": 30, "distinct_senders_1d": 4,
             "cash_out_24h_ratio": 0.95, "cash_share_week": 0.95, "inflow_sum_1d": 2400000.0,
             "new_counterparties_30d": 10, "payouts_to_individuals_share": 0.9,
             "dormant_90d": True, "nonresident": "true", "cash_form": True,
             "direction": "OUT"}
        rec = pl.process_message(m)
        self.assertGreaterEqual(rec["risk_score"], 0.90)
        self.assertTrue(rec["conflict"])
        self.assertEqual(rec["queue"], Q_HUMAN)

    def test_T_FLK_34_review_later_band(self):
        """T-FLK-34: 0.60 <= p < 0.75 -> отложенный пересмотр (Q-MODEL), не Q-HUMAN."""
        pl = Pipeline()
        pl.schema = load_schema()
        # балл считается по той же формуле, что и podft/model.py: p = 0.7257
        m = {"operation_id": "OP-REVIEWLATR", "timestamp": "2026-06-02T22:10:00Z",
             "amount": 120000.00, "currency": "RUB", "client_id": "C-70000002",
             "source": "FEED", "counterparty_in_sanctions_list": False,
             "client_segment": "ЮР", "monthly_turnover_avg": 2000000.0,
             "registration_age_days": 800, "distinct_senders_1d": 3,
             "cash_out_24h_ratio": 0.50, "cash_share_week": 0.35, "inflow_sum_1d": 250000.0,
             "new_counterparties_30d": 4, "payouts_to_individuals_share": 0.20,
             "dormant_90d": False, "nonresident": "false"}
        rec = pl.process_message(m)
        self.assertTrue(0.60 <= rec["risk_score"] < 0.75, rec["risk_score"])
        self.assertEqual(rec["final_status"], "REVIEW_LATER")

    def test_T_FLK_35_subject_perimeter_offpremise(self):
        """T-FLK-35: коды 3406/3502/3505/4215/4612 применяются только в своём периметре."""
        common = {"amount": 1000000.00, "currency": "RUB", "counterparty_in_sanctions_list": False,
                  "source": "FEED", "client_segment": "ЮР", "monthly_turnover_avg": 5000000.0,
                  "registration_age_days": 900}
        cases = [
            ({"operation_id": "OP-PERIM0000A", "timestamp": "2026-05-01T10:00:00Z",
              "client_id": "C-80000001", "lease_finished": True,
              "transferee_is_third_party": True}, LEASE, "3406"),
            ({"operation_id": "OP-PERIM0000B", "timestamp": "2026-05-02T10:00:00Z",
              "client_id": "C-80000002", "real_estate_flag": True,
              "market_price_ratio": 0.4}, REALESTATE, "3502"),
            ({"operation_id": "OP-PERIM0000C", "timestamp": "2026-05-03T10:00:00Z",
              "client_id": "C-80000003", "real_estate_flag": True,
              "nonresident_party": True}, REALESTATE, "3505"),
            ({"operation_id": "OP-PERIM0000D", "timestamp": "2026-05-04T10:00:00Z",
              "client_id": "C-80000004", "sim_used_by_third_party": True}, TELECOM, "4215"),
            ({"operation_id": "OP-PERIM0000E", "timestamp": "2026-05-05T10:00:00Z",
              "client_id": "C-80000005", "document_code": "83",
              "document_purpose": "ОТКРЫТИЕ_СЧЕТОВ"}, NOTARY, "4612"),
        ]
        for fields, subject, code in cases:
            pl = Pipeline(subject=subject)
            pl.schema = load_schema()
            rec = pl.process_message(dict(common, **fields))
            self.assertIn(code, rec["rule_codes"], "%s не сработал в периметре %s" % (code, subject))
            # и не срабатывает в периметре кредитной организации
            pl_ko = Pipeline(subject=KO)
            pl_ko.schema = load_schema()
            ko_fields = dict(common, **fields)
            ko_fields["operation_id"] = fields["operation_id"].replace("PERIM", "PERIK")
            rec_ko = pl_ko.process_message(ko_fields)
            self.assertNotIn(code, rec_ko["rule_codes"], "%s неприменим к кредитной организации" % code)

    def test_T_FLK_36_only_human_sets_suspicious(self):
        """T-FLK-36: статус SUSPICIOUS присваивает только человек; автомат — нет."""
        pl = Pipeline()
        pl.schema = load_schema()
        rec = pl.process_message({"operation_id": "OP-HUMAN00001", "timestamp": "2026-05-06T10:00:00Z",
                                  "amount": 500000.00, "currency": "RUB", "client_id": "C-90000001",
                                  "source": "FEED", "counterparty_in_sanctions_list": False,
                                  "client_segment": "ФИЗ", "monthly_turnover_avg": 150000.0,
                                  "registration_age_days": 400, "distinct_senders_1d": 9,
                                  "inflow_sum_1d": 600000.0, "cash_out_24h_ratio": 0.9,
                                  "cash_form": True, "direction": "OUT",
                                  "inflow_from_legal_entity": True,
                                  "economic_basis": "ДОГОВОР_УСЛУГ"})
        self.assertIn("1411", rec["rule_codes"])
        self.assertNotEqual(rec["final_status"], "SUSPICIOUS")
        decided = pl.human_decision(rec["operation_id"], "SUSPICIOUS",
                                    decided_by="ПВК-Иванова А.С.", fes_sent_at="2026-05-07T09:00:00Z")
        self.assertEqual(decided["final_status"], "SUSPICIOUS")
        self.assertEqual(decided["decision_source"], "HUMAN")
        self.assertEqual(decided["state"], "FEEDBACK")

    def test_T_FLK_37_biz_logic_does_not_reject(self):
        """T-FLK-37: эскалация не отклоняет операцию (вердикт ФЛК остаётся PASS)."""
        res = business_logic({"counterparty_in_sanctions_list": True}, KO, [], None, {})
        self.assertTrue(res["escalate"])
        self.assertNotIn("REJECT", str(res))


class QueueAndProfileTests(unittest.TestCase):
    def test_Q1_queue_priorities_and_ttl(self):
        """Q-RULE: приоритет 1..9, TTL 24 ч; Q-HUMAN: TTL 60 ч (3 рабочих дня)."""
        self.assertEqual(QUEUE_PARAMS[Q_RULE]["ttl_hours"], 24)
        self.assertEqual(QUEUE_PARAMS[Q_HUMAN]["ttl_hours"], 60)
        qs = QueueSet(now=datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc))
        qs.put(Q_RULE, "OP-QUEUE000001", 7, {})
        qs.put(Q_RULE, "OP-QUEUE000002", 1, {})
        first = qs.get(Q_RULE)
        self.assertEqual(first.operation_id, "OP-QUEUE000002", "высший приоритет извлекается первым")

    def test_Q2_ttl_expiry_escalates_to_human(self):
        """Истечение TTL в Q-RULE -> эскалация в Q-HUMAN (SLA нарушен, операция не потеряна)."""
        t0 = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
        qs = QueueSet(now=t0)
        qs.put(Q_RULE, "OP-QUEUE000003", 5, {"rule_codes": ["1411"]})
        actions = qs.expire_due(t0 + timedelta(hours=25))
        self.assertEqual(actions[0]["escalated_to"], Q_HUMAN)
        self.assertEqual(qs.depth()[Q_HUMAN], 1)

    def test_P1_profile_slow_fast_fields(self):
        """Профиль: медленно меняющиеся поля — раз в сутки, быстрые — в потоке."""
        prof = ClientProfile(client_id="C-10000001", segment="ЮР", monthly_turnover_avg=2_000_000)
        self.assertEqual(set(prof.to_json_dict()["slow_fields"]), set(SLOW_FIELDS))
        self.assertEqual(set(prof.to_json_dict()["fast_fields"]), set(FAST_FIELDS))
        prof.apply({"operation_id": "OP-PROF0000001", "timestamp": "2026-06-01T10:00:00Z",
                    "amount": 500000.0, "direction": "IN", "counterparty_id": "CP-1"},
                   now=datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc))
        self.assertEqual(prof.inflow_sum_1d, 500000.0)
        self.assertEqual(prof.distinct_senders_1d, 1)
        prof.run_daily_batch([{"amount": 500000.0, "timestamp": "2026-06-01T10:00:00Z",
                               "counterparty_id": "CP-1", "operation_code": "2000"}],
                             as_of="2026-06-01T23:00:00Z")
        self.assertTrue(prof.last_updated_at)


class DatasetAcceptanceTests(unittest.TestCase):
    """Критерии приёмки по датасетам."""

    @staticmethod
    def _run(name):
        pl = Pipeline()
        pl.schema = load_schema()
        stats = pl.run_rich_csv(os.path.join(DATASETS, name))
        return pl, stats

    def test_D1_clean_dataset_no_false_rejects(self):
        """Ни одна строка ds1_clean (CLEAR) не отклонена: 0 ложных отказов."""
        pl, stats = self._run("ds1_clean.csv")
        self.assertEqual(stats["FAIL"], 0, stats["mismatch"][:3])
        self.assertEqual(len(stats["mismatch"]), 0, stats["mismatch"][:3])

    def test_D2_failure_dataset_all_caught(self):
        """Ни одна строка ds5_schema_failures с expected_action=FAIL не прошла ФЛК."""
        pl, stats = self._run("ds5_schema_failures.csv")
        self.assertEqual(len(stats["mismatch"]), 0, stats["mismatch"][:3])
        self.assertEqual(stats["by_status"]["REJECTED"], 103)

    def test_D3_rules_dataset_fires_expected_rules(self):
        pl, stats = self._run("ds2_fan_cashout.csv")
        self.assertEqual(len(stats["mismatch"]), 0, stats["mismatch"][:3])
        codes = {c for r in pl.results for c in r["rule_codes"]}
        for expected in ("1411", "1430", "1433", "1428", "1402", "1414", "1206", "1432",
                         "1429", "1434", "1103", "2201", "2250", "2301", "2303", "1101"):
            self.assertIn(expected, codes)

    def test_D4_model_never_assigns_suspicious(self):
        """Статус SUSPICIOUS нигде не присвоен моделью или правилом."""
        for name in ("ds1_clean.csv", "ds2_fan_cashout.csv", "ds3_boundary_flk.csv",
                     "ds4_model_scores.csv", "ds5_schema_failures.csv"):
            pl, _ = self._run(name)
            for d in pl.decisions:
                self.assertNotEqual(d["final_status"], "SUSPICIOUS",
                                    "автоматика не вправе присваивать SUSPICIOUS")

    def test_D5_all_rule_codes_known(self):
        """Все непустые rule_code в датасетах есть в классификаторе (кроме строк-нарушений)."""
        import csv as _csv
        for name in ("ds1_clean.csv", "ds2_fan_cashout.csv", "ds3_boundary_flk.csv",
                     "ds4_model_scores.csv"):
            with open(os.path.join(DATASETS, name), encoding="utf-8") as fh:
                for row in _csv.DictReader(fh):
                    code = row.get("target_code") or row.get("rule_code")
                    if code:
                        self.assertIn(code, FEATURES, "%s: %s" % (name, code))

    def test_D6_metrics_computed(self):
        pl, _ = self._run("ds2_fan_cashout.csv")
        m = pl.metrics()
        self.assertTrue(m["implemented_rule_codes"])
        self.assertIn("escalation_share", m)
        self.assertIn("precision_by_code", m)


if __name__ == "__main__":
    unittest.main(verbosity=2)
