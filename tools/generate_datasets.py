#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Генератор тестовых датасетов подсистемы детектирования (115-ФЗ).

Запуск:      python3 tools/generate_datasets.py
Воспроизводимость: SEED = 42, только стандартная библиотека (random, csv, math, datetime).
Версия генератора: 1.0.0. Пять файлов в data/datasets/:

  ds1_clean.csv          ~320 строк — чистые операции (PASS / CLEAR);
  ds2_fan_cashout.csv    ~150 строк — веерное обналичивание и смежные схемы (срабатывание правил);
  ds3_boundary_flk.csv   ~64 строки — граничные случаи ФЛК по тест-плану;
  ds4_model_scores.csv   ~140 строк — операции без правил, разные уровни скоринг-балла;
  ds5_schema_failures.csv ~96 строк — нарушения контракта сообщения (ожидаемый FAIL).

Коды признаков во всех файлах — только из классификатора podft/features.py
(подтверждены перечнями: приложение к Положению Банка России N 860-П,
справочник кодов ФЭС к приказу Росфинмониторинга N 219, перечень к приказу
Росфинмониторинга N 18).
"""

import csv
import math
import os
import random
from datetime import datetime, timedelta, timezone

SEED = 42
GEN_VERSION = "1.0.0"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "data", "datasets")

CORE_COLS = ["operation_id", "timestamp", "amount", "currency", "client_id", "client_segment",
             "source", "risk_score", "rule_code", "operation_code", "direction", "cash_form",
             "counterparty_in_sanctions_list", "counterparty_in_cb_warning_list",
             "real_estate_flag"]
DERIVED_COLS = [
    "monthly_turnover_avg", "distinct_senders_1d", "inflow_sum_1d", "cash_out_24h_ratio",
    "wage_payment", "market_price_ratio", "budget_source", "transit_character", "dormant_90d",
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
    "econ_sense_missing", "agreement_mismatch",
]
META_COLS = ["expected_action", "expected_status", "test_case_id", "note", "extra",
             "target_code"]
COLUMNS = CORE_COLS + DERIVED_COLS + META_COLS

BASE_TS = datetime(2026, 1, 1, tzinfo=timezone.utc)
LAST_TS = datetime(2026, 12, 21, tzinfo=timezone.utc)
# синтетическая лента не должна заглядывать в будущее относительно запуска генератора
NOW_CAP = datetime.now(timezone.utc).replace(microsecond=0)
OP_CODES = ["1000", "2000", "3000", "4000", "5000", "6000", "6201", "8001", "8002"]


# --------------------------------------------------------------------------- #
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def rnd_ts(rng: random.Random, not_after: datetime = None) -> str:
    """not_after — ограничитель для синтетических лент: не позже текущего момента."""
    """Неравномерные метки времени: пики — конец месяца, 10-е число, пн 09:00-11:00."""
    for _ in range(200):
        day_offset = rng.randint(0, (LAST_TS - BASE_TS).days)
        dt = BASE_TS + timedelta(days=day_offset)
        dom = dt.day
        roll = rng.random()
        if dom >= 27 and roll < 0.45:
            break
        if dom == 10 and roll < 0.40:
            break
        if dt.weekday() == 0 and roll < 0.35:
            break
        if roll < 0.12:
            break
    hour = rng.choice([9, 10, 11, 12, 14, 15, 16, 17]) if rng.random() < 0.75 \
        else rng.randint(0, 23)
    dt = dt.replace(hour=hour, minute=rng.randint(0, 59), second=rng.randint(0, 59))
    if not_after and dt > not_after:
        dt = not_after - timedelta(days=1)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def op_id(rng: random.Random, prefix: str, used: set) -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    for _ in range(500):
        body = prefix + "".join(rng.choice(alphabet) for _ in range(9))
        oid = "OP-" + body
        if oid not in used:
            used.add(oid)
            return oid
    raise RuntimeError("не удалось сгенерировать уникальный operation_id")


def client_id(rng: random.Random) -> str:
    return "C-%08d" % rng.randint(10_000_000, 99_999_999)


def blank_row() -> dict:
    return {c: "" for c in COLUMNS}


def put(row: dict, **kw) -> dict:
    for k, v in kw.items():
        if isinstance(v, bool):
            v = "true" if v else "false"
        row[k] = v
    return row


def base_row(rng, used, prefix, *, segment="ЮР", source="FEED", amount="250000.00",
             currency="RUB", direction="OUT", operation_code="2000", **kw) -> dict:
    row = blank_row()
    put(row,
        operation_id=op_id(rng, prefix, used),
        timestamp=rnd_ts(rng, NOW_CAP),
        amount=amount,
        currency=currency,
        client_id=kw.pop("client_id", client_id(rng)),
        client_segment=segment,
        source=source,
        operation_code=operation_code,
        direction=direction,
        cash_form=kw.pop("cash_form", False),
        counterparty_in_sanctions_list=kw.pop("counterparty_in_sanctions_list", False),
        counterparty_in_cb_warning_list=kw.pop("counterparty_in_cb_warning_list", False),
        real_estate_flag=kw.pop("real_estate_flag", False),
        counterparty_id=kw.pop("counterparty_id", "CP-%06d" % rng.randint(0, 999999)),
        counterparty_segment=kw.pop("counterparty_segment", "ЮР"),
    )
    for k, v in kw.items():
        put(row, **{k: v})
    return row


# --------------------------------------------------------------------------- #
def model_p(**f) -> float:
    """Тот же расчёт, что podft/model.py (веса зафиксированы там же)."""
    w = {"b": -2.30, "fan_senders": 0.45, "cash_ratio": 2.10, "cash_share_week": 1.20,
         "inflow_vs_baseline": 0.55, "small_amount_pattern": 0.40, "night_activity": 0.35,
         "new_client": 0.50, "dormant_wakeup": 0.60, "counterparty_diversity": 0.30,
         "individual_payouts": 0.45, "nonresident": 0.25}
    z = w["b"] + (w["fan_senders"] * math.log(f.get("senders", 0) + 1)
                  + w["cash_ratio"] * f.get("ratio", 0.0)
                  + w["cash_share_week"] * f.get("week", 0.0)
                  + w["inflow_vs_baseline"] * math.log10(max(f.get("mult", 1.0), 1.0))
                  + w["small_amount_pattern"] * f.get("small", 1.0)
                  + w["night_activity"] * f.get("night", 0.0)
                  + w["new_client"] * f.get("new", 0.0)
                  + w["dormant_wakeup"] * f.get("dormant", 0.0)
                  + w["counterparty_diversity"] * f.get("diversity", 0.0)
                  + w["individual_payouts"] * f.get("payouts", 0.0)
                  + w["nonresident"] * f.get("nonres", 0.0))
    return round(1 / (1 + math.exp(-z)), 4)



def model_row(rng, used, prefix, f, *, segment="ФИЗ", tc="DS4-MODEL", note="", **extra):
    """Строит строку так, чтобы скоринг-балл совпал с расчётом podft/model.py.

    Все признаки задаются явно и округляются до точности CSV: час метки времени,
    возраст клиента, суммы, доли, признак 'спящего' счёта, нерезидентность.
    Эталонный балл считается по тем же значениям, что попадут в файл, поэтому
    ожидаемое состояние операции сверяется строка за строкой.
    """
    monthly = round(rng.uniform(200_000, 3_000_000), 2)
    daily = monthly / 20.0                       # базовый дневной оборот, как в модели
    inflow = round(min(daily * float(f.get("mult", 1.0)), 2_400_000.0), 2)
    f2 = dict(f)
    f2["senders"] = int(f.get("senders", 0))
    f2["ratio"] = round(float(f.get("ratio", 0.0)), 2)
    f2["week"] = round(float(f.get("week", 0.0)), 2)
    f2["mult"] = max(inflow / daily, 1.0)
    f2["diversity"] = round(int(round(float(f.get("diversity", 0.0)) * 10)) / 10.0, 1)
    f2["payouts"] = round(float(f.get("payouts", 0.0)), 2)
    p = model_p(**f2)

    hour = 22 if f2.get("night") else 12
    day = (NOW_CAP - timedelta(days=rng.randint(1, 300))).strftime("%Y-%m-%d")
    ts = "%sT%02d:%02d:%02dZ" % (day, hour, rng.randint(0, 59), rng.randint(0, 59))
    r = base_row(rng, used, prefix, segment=segment, source="FEED", timestamp=ts,
                 amount="%.2f" % rng.uniform(20_000, 550_000),
                 direction=rng.choice(["OUT", "OUT", "IN"]),
                 cash_form=bool(f2["ratio"] > 0.5),
                 monthly_turnover_avg="%.2f" % monthly,
                 registration_age_days=30 if f2.get("new") else 800,
                 distinct_senders_1d=f2["senders"],
                 cash_out_24h_ratio="%.2f" % f2["ratio"],
                 cash_share_week="%.2f" % f2["week"],
                 inflow_sum_1d="%.2f" % inflow,
                 new_counterparties_30d=int(round(f2["diversity"] * 10)),
                 payouts_to_individuals_share="%.2f" % f2["payouts"],
                 dormant_90d=bool(f2.get("dormant")),
                 nonresident=("true" if f2.get("nonres") else "false"),
                 client_id=client_id(rng))
    if p >= 0.75:
        action, status = "ESCALATE", "PENDING_HUMAN"
    elif p >= 0.60:
        action, status = "PASS", "REVIEW_LATER"
    else:
        action, status = "PASS", "CLEAR"
    put(r, expected_action=action, expected_status=status, test_case_id=tc,
        note="%s скоринг-балл %.4f" % (note, p))
    return r


# ============================== DS1: чистые ================================== #
def gen_ds1(rng, used) -> list:
    rows = []
    corp_clients = [client_id(rng) for _ in range(40)]
    phys_clients = [client_id(rng) for _ in range(30)]
    ip_clients = [client_id(rng) for _ in range(10)]
    for i in range(320):
        kind = rng.random()
        if kind < 0.55:
            row = base_row(rng, used, "C", segment="ЮР", amount="%.2f" % rng.uniform(50_000, 900_000),
                           client_id=rng.choice(corp_clients),
                           monthly_turnover_avg="%.2f" % rng.uniform(2_000_000, 40_000_000),
                           registration_age_days=rng.randint(400, 4000),
                           tax_share="%.3f" % rng.uniform(0.02, 0.15),
                           operation_code=rng.choice(["2000", "3000", "4000", "5000"]),
                           cash_form=False, direction="OUT",
                           economic_basis="ХОЗЯЙСТВЕННАЯ_ДЕЯТЕЛЬНОСТЬ")
        elif kind < 0.85:
            row = base_row(rng, used, "C", segment="ФИЗ", amount="%.2f" % rng.uniform(500, 80_000),
                           client_id=rng.choice(phys_clients),
                           monthly_turnover_avg="%.2f" % rng.uniform(60_000, 400_000),
                           registration_age_days=rng.randint(300, 3000),
                           direction=rng.choice(["IN", "OUT", "OUT"]),
                           wage_payment=True if rng.random() < 0.4 else False,
                           economic_basis=rng.choice(["ЗАРПЛАТА", "ПОКУПКА", "ПЕРЕВОД_РОДСТВЕННИКУ"]),
                           cash_form=False)
        else:
            row = base_row(rng, used, "C", segment="ИП", amount="%.2f" % rng.uniform(10_000, 300_000),
                           client_id=rng.choice(ip_clients),
                           monthly_turnover_avg="%.2f" % rng.uniform(500_000, 4_000_000),
                           registration_age_days=rng.randint(300, 2500),
                           tax_share="%.3f" % rng.uniform(0.03, 0.10),
                           direction="OUT", cash_form=False)
        put(row, source="FEED", rule_code="", expected_action="PASS", expected_status="CLEAR",
            test_case_id="DS1-CLEAN", note="обычная операция клиента")
        rows.append(row)
    return rows


# ====================== DS2: веерное обналичивание =========================== #
def gen_ds2(rng, used) -> list:
    rows = []

    def add(n, fn):
        for _ in range(n):
            rows.append(fn(rng, used))

    def fan_1411_1430(rng, used):
        amount = "%.2f" % rng.uniform(320_000, 900_000)
        r = base_row(rng, used, "F", segment="ФИЗ", amount=amount, direction="OUT",
                     cash_form=True, operation_code="6201",
                     distinct_senders_1d=rng.randint(6, 18),
                     inflow_sum_1d="%.2f" % rng.uniform(350_000, 900_000),
                     cash_out_24h_ratio="%.2f" % rng.uniform(0.85, 0.99),
                     wage_payment=False, inflow_from_legal_entity=True,
                     economic_basis="ОКАЗАНИЕ_УСЛУГ",
                     counterparty_id="", counterparty_segment="",
                     monthly_turnover_avg="%.2f" % rng.uniform(80_000, 300_000),
                     registration_age_days=rng.randint(60, 900))
        return put(r, target_code="1411", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-FAN", note="веер: приходы от множества юрлиц, снятие наличных")

    def payout_1430(rng, used):
        r = base_row(rng, used, "F", segment="ФИЗ", amount="%.2f" % rng.uniform(150_000, 700_000),
                     direction="OUT", cash_form=True, operation_code="6201",
                     cash_out_24h_ratio="%.2f" % rng.uniform(0.82, 0.98),
                     inflow_from_legal_entity=True, economic_basis="ДОГОВОР_УСЛУГ",
                     distinct_senders_1d=rng.randint(1, 3),
                     inflow_sum_1d="%.2f" % rng.uniform(160_000, 720_000),
                     monthly_turnover_avg="%.2f" % rng.uniform(60_000, 250_000),
                     registration_age_days=rng.randint(200, 2000))
        return put(r, target_code="1430", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-PAYOUT", note="снятие физлицом поступившего от юрлица")

    def payouts_1433(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(80_000, 400_000),
                     direction="OUT", operation_code="5000", wage_payment=False,
                     counterparty_segment="ФИЗ",
                     payouts_to_individuals_count_30d=rng.randint(12, 60),
                     payouts_to_individuals_share="%.2f" % rng.uniform(0.35, 0.9),
                     monthly_turnover_avg="%.2f" % rng.uniform(3_000_000, 20_000_000),
                     registration_age_days=rng.randint(120, 1500))
        return put(r, target_code="1433", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-PAYIND", note="регулярные выплаты юрлица физлицам")

    def card_1428(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(300_000, 600_000),
                     direction="OUT", cash_form=True, operation_code="6201", corporate_card=True,
                     cash_share_week="%.2f" % rng.uniform(0.32, 0.6),
                     corporate_cards_count=rng.randint(3, 8),
                     single_cash_amount_ceiling_hit=1, end_of_day_withdrawal=True,
                     counterparty_transit_flags=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(2_000_000, 10_000_000),
                     registration_age_days=rng.randint(90, 700))
        return put(r, target_code="1428", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-CORPCARD", note="наличные с корпоративных карт")

    def dormant_1402(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(3_200_000, 9_000_000),
                     direction="IN", operation_code="3000", dormant_90d=True,
                     inflow_sum_1d="%.2f" % rng.uniform(3_200_000, 9_000_000),
                     outflow_other_bank_same_day=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(1_000_000, 5_000_000),
                     registration_age_days=rng.randint(500, 3000))
        return put(r, target_code="1402", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-DORMANT", note="ожил 'спящий' счёт, крупные поступления")

    def transit_1414(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(1_000_000, 8_000_000),
                     direction="OUT", operation_code="3000", transit_character=True,
                     outflow_lag_days=rng.randint(1, 3), tax_share="%.4f" % rng.uniform(0.0, 0.004),
                     no_hoz_operations=True, registration_age_days=rng.randint(20, 170),
                     authorized_capital_rub=rng.choice([10_000, 20_000, 50_000]),
                     monthly_turnover_avg="%.2f" % rng.uniform(1_000_000, 15_000_000))
        return put(r, target_code="1414", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-TRANSIT", note="транзит молодого юрлица без хозяйственной жизни")

    def budget_1206(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(500_000, 4_000_000),
                     direction="OUT", cash_form=True, operation_code="3000", budget_source=True,
                     cash_out_24h_ratio="%.2f" % rng.uniform(0.85, 0.99),
                     monthly_turnover_avg="%.2f" % rng.uniform(2_000_000, 20_000_000),
                     registration_age_days=rng.randint(100, 2000))
        return put(r, target_code="1206", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-BUDGET", note="признаки обналичивания бюджетных средств")

    def scrap_1432(rng, used):
        r = base_row(rng, used, "F", segment="ИП", amount="%.2f" % rng.uniform(500_000, 4_500_000),
                     direction="OUT", cash_form=True, operation_code="6201",
                     purpose="ЛОМ_ДРАГМЕТАЛЛОВ", scrap_cash_share="%.2f" % rng.uniform(0.35, 0.95),
                     cash_out_1d="%.2f" % rng.uniform(1_000_000, 5_000_000),
                     monthly_turnover_avg="%.2f" % rng.uniform(1_000_000, 6_000_000),
                     registration_age_days=rng.randint(200, 2000))
        return put(r, target_code="1432", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-SCRAP", note="наличные на закупку лома драгметаллов")

    def trade_1429(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(200_000, 2_000_000),
                     direction="OUT", operation_code="3000",
                     counterparty_type="ТОРГОВАЯ_ОРГАНИЗАЦИЯ", cash_compensation_suspect=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(2_000_000, 25_000_000),
                     registration_age_days=rng.randint(300, 3000))
        return put(r, target_code="1429", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-TRADE", note="безналичная компенсация торговой выручки")

    def pos_1434(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(100_000, 950_000),
                     direction="OUT", operation_code="6201", corporate_card=True,
                     channel="POS", counterparty_type="ТОРГОВАЯ_ОРГАНИЗАЦИЯ",
                     cash_compensation_suspect=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(1_000_000, 12_000_000),
                     registration_age_days=rng.randint(200, 2000))
        return put(r, target_code="1434", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-POS", note="покупка корпоративной картой у торговой организации")

    def split_1103(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(300_000, 900_000),
                     direction="OUT", operation_code="3000",
                     same_payee_ops_today=rng.randint(3, 7),
                     same_payee_sum_today="%.2f" % rng.uniform(1_000_001, 4_000_000),
                     monthly_turnover_avg="%.2f" % rng.uniform(2_000_000, 20_000_000),
                     registration_age_days=rng.randint(300, 3000))
        return put(r, target_code="1103", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-SPLIT", note="дробление платежей ниже порога обязательного контроля")

    def ft_2201(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(50_000, 900_000),
                     direction="OUT", operation_code="3000", rospf_list_hit=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(1_000_000, 8_000_000),
                     registration_age_days=rng.randint(200, 2000))
        return put(r, target_code="2201", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-FT", note="совпадение с Перечнем Росфинмониторинга (ФТ)")

    def ft_2250(rng, used):
        r = base_row(rng, used, "F", segment="ФИЗ", amount="%.2f" % rng.uniform(20_000, 300_000),
                     direction="OUT", operation_code="6201", ft_indicator_hit=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(50_000, 300_000),
                     registration_age_days=rng.randint(100, 2000))
        return put(r, target_code="2250", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-FT2", note="индикаторы ФТ уполномоченного органа")

    def warn_2301(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(100_000, 900_000),
                     direction="OUT", operation_code="3000", client_in_cb_warning_list=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(1_000_000, 9_000_000),
                     registration_age_days=rng.randint(200, 2000))
        return put(r, target_code="2301", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-WARN1", note="клиент в предупредительном списке Банка России")

    def warn_2303(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(100_000, 900_000),
                     direction="OUT", operation_code="3000", counterparty_in_cb_warning_list=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(1_000_000, 9_000_000),
                     registration_age_days=rng.randint(200, 2000))
        return put(r, target_code="2303", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-WARN3", note="контрагент в предупредительном списке Банка России")

    def nosense_1101(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(200_000, 3_000_000),
                     direction="OUT", operation_code="4000", econ_sense_missing=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(2_000_000, 20_000_000),
                     registration_age_days=rng.randint(300, 3000))
        return put(r, target_code="1101", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-NOSENSE", note="операция без очевидного экономического смысла")

    def price_1187(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(500_000, 5_000_000),
                     direction="OUT", operation_code="3000",
                     market_price_ratio="%.2f" % rng.choice([2.4, 3.1, 0.4, 0.35]),
                     monthly_turnover_avg="%.2f" % rng.uniform(2_000_000, 25_000_000),
                     registration_age_days=rng.randint(300, 3000))
        return put(r, target_code="1187", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-PRICE", note="отклонение суммы от рыночной цены в 2+ раза")

    def lease_3406(rng, used):
        r = base_row(rng, used, "F", segment="ЮР", amount="%.2f" % rng.uniform(500_000, 9_000_000),
                     direction="OUT", operation_code="7000", lease_finished=True,
                     transferee_is_third_party=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(2_000_000, 30_000_000),
                     registration_age_days=rng.randint(300, 3000))
        return put(r, target_code="3406", expected_action="ESCALATE",
                   expected_status="PENDING_HUMAN", test_case_id="DS2-OFFPERIMETER",
                   note="периметр лизинговой компании; сумма выше порога ст. 6 -> эскалация ОК")

    def restate_3502(rng, used):
        r = base_row(rng, used, "F", segment="ФИЗ", amount="%.2f" % rng.uniform(2_000_000, 9_000_000),
                     direction="OUT", operation_code="8001", real_estate_flag=True,
                     market_price_ratio="%.2f" % rng.choice([0.45, 2.3]),
                     monthly_turnover_avg="%.2f" % rng.uniform(200_000, 2_000_000),
                     registration_age_days=rng.randint(300, 3000))
        return put(r, target_code="3502", expected_action="PASS", expected_status="UNUSUAL",
                   test_case_id="DS2-OFFPERIMETER",
                   note="вне периметра КО; для КО срабатывает общий признак 1187")

    def telecom_4215(rng, used):
        r = base_row(rng, used, "F", segment="ФИЗ", amount="%.2f" % rng.uniform(5_000, 100_000),
                     direction="OUT", operation_code="9000", sim_used_by_third_party=True,
                     monthly_turnover_avg="%.2f" % rng.uniform(20_000, 200_000),
                     registration_age_days=rng.randint(100, 2000))
        return put(r, target_code="4215", expected_action="PASS", expected_status="CLEAR",
                   test_case_id="DS2-OFFPERIMETER", note="периметр оператора связи")

    def notary_4612(rng, used):
        r = base_row(rng, used, "F", segment="ФИЗ", amount="0.00" if False else "100000.00",
                     direction="OUT", operation_code="9500", document_code="83",
                     document_purpose="ОТКРЫТИЕ_СЧЕТОВ",
                     monthly_turnover_avg="%.2f" % rng.uniform(20_000, 200_000),
                     registration_age_days=rng.randint(100, 2000))
        return put(r, target_code="4612", expected_action="PASS", expected_status="CLEAR",
                   test_case_id="DS2-OFFPERIMETER", note="периметр нотариуса")

    add(22, fan_1411_1430)
    add(18, payout_1430)
    add(14, payouts_1433)
    add(12, card_1428)
    add(10, dormant_1402)
    add(12, transit_1414)
    add(10, budget_1206)
    add(8, scrap_1432)
    add(8, trade_1429)
    add(8, pos_1434)
    add(8, split_1103)
    add(5, ft_2201)
    add(4, ft_2250)
    add(6, warn_2301)
    add(6, warn_2303)
    add(6, nosense_1101)
    add(4, price_1187)
    add(3, lease_3406)
    add(3, restate_3502)
    add(2, telecom_4215)
    add(2, notary_4612)
    return rows


# ========================= DS3: границы ФЛК по тест-плану ==================== #
def gen_ds3(rng, used) -> list:
    rows = []

    def std(tc, note, action="PASS", status="CLEAR", **kw):
        """Первичное сообщение ленты (source=FEED): ни кода признака, ни балла в нём нет."""
        kw.setdefault("source", "FEED")
        target = kw.pop("rule_code", "")
        r = base_row(rng, used, "B", amount=kw.pop("amount", "150000.00"), **kw)
        out = put(r, expected_action=action, expected_status=status, test_case_id=tc, note=note)
        if target:
            out["target_code"] = target
        return out

    rows.append(std("T-FLK-13", "ровно текущее время (в допуске +5 мин)",
                    timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
    rows.append(std("T-FLK-15", "нижняя граница диапазона метки времени",
                    timestamp="2026-01-01T00:00:00Z"))
    rows.append(std("T-FLK-19", "risk_score = 1.0 при source=MODEL: схема проходит; "
                                "балл >= 0.90 без правил -> конфликт, эскалация человеку",
                    action="ESCALATE", status="PENDING_HUMAN",
                    source="MODEL", risk_score="1.0",
                    distinct_senders_1d=0, cash_out_24h_ratio="0.0", cash_share_week="0.0",
                    inflow_sum_1d="150000.00", monthly_turnover_avg="3000000.00",
                    registration_age_days=900, new_counterparties_30d=0,
                    payouts_to_individuals_share="0.0", dormant_90d=False))
    rows.append(std("T-FLK-26", "amount = верхняя граница 10^12 (одновременно обязательный контроль)",
                    action="ESCALATE", status="PENDING_HUMAN", amount="1000000000000.00"))
    rows.append(std("T-FLK-24", "валюта USD", currency="USD"))
    rows.append(std("T-FLK-24b", "валюта EUR", currency="EUR"))

    # T-FLK-27: санкционный контрагент при сумме < 1 млн -> ESCALATE
    r = std("T-FLK-27", "санкционный список при сумме < 1 млн -> эскалация человеку",
            action="ESCALATE", status="PENDING_HUMAN",
            amount="250000.00", counterparty_in_sanctions_list=True)
    rows.append(r)

    # T-FLK-04: ровно порог ст. 6 (1 000 000.00) -> PASS + mandatory_control
    rows.append(std("T-FLK-04", "порог обязательного контроля 1 000 000.00 -> эскалация ОК",
                    action="ESCALATE", status="PENDING_HUMAN", amount="1000000.00"))

    # T-FLK-28/29: пороги по недвижимости (приказ N 13)
    rows.append(std("T-FLK-28", "5 000 000.01 + вид 8001: превышение порога посредника 5 млн",
                    action="ESCALATE", status="PENDING_HUMAN",
                    amount="5000000.01", operation_code="8001", real_estate_flag=True))
    rows.append(std("T-FLK-29", "75 000 000.00 кредитная организация: превышение порога 75 млн",
                    action="ESCALATE", status="PENDING_HUMAN",
                    amount="75000000.00", operation_code="8001", real_estate_flag=True))
    rows.append(std("T-FLK-29b", "74 999 999.99 — ниже порога 75 млн, но выше порога ст. 6",
                    action="ESCALATE", status="PENDING_HUMAN",
                    amount="74999999.99", operation_code="8001", real_estate_flag=True))

    # T-FLK-30: модель >= 0.90 без правил -> конфликт правила и модели, эскалация
    rows.append(model_row(rng, used, "B",
                          dict(senders=4, ratio=0.95, week=0.95, mult=20, small=1, night=1,
                               new=1, dormant=1, diversity=1.0, payouts=0.9, nonres=1),
                          tc="T-FLK-30", note="конфликт: модель выше 0.90, правил нет"))

    # T-FLK-31: группа 22 — высший приоритет очереди
    rows.append(std("T-FLK-31", "код группы 22 -> приоритет 1 в Q-RULE",
                    action="PASS", status="UNUSUAL", rule_code="2201", rospf_list_hit=True))

    # T-FLK-32: отложенный пересмотр при 0.60 <= p < 0.75
    rows.append(model_row(rng, used, "B",
                          dict(senders=3, ratio=0.55, week=0.40, mult=5, small=1, night=1,
                               new=1, dormant=0, diversity=0.5, payouts=0.30, nonres=0),
                          tc="T-FLK-32", note="отложенный пересмотр"))

    # T-FLK-33: решение человека -> SUSPICIOUS (статус присваивает только человек)
    rows.append(std("T-FLK-33", "исходная операция до решения уполномоченного лица",
                    action="PASS", status="UNUSUAL", rule_code="1411", segment="ФИЗ",
                    distinct_senders_1d=8, inflow_sum_1d="600000.00",
                    cash_out_24h_ratio="0.9", cash_form=True, direction="OUT",
                    inflow_from_legal_entity=True, economic_basis="ДОГОВОР_УСЛУГ",
                    operation_code="6201"))

    # T-FLK-20/T-FLK-21: код признака
    rows.append(std("T-FLK-20", "валидный код правила 1101", action="PASS", status="UNUSUAL",
                    rule_code="1101", econ_sense_missing=True))
    return rows


# ========================== DS4: скоринг модели ============================== #
def gen_ds4(rng, used) -> list:
    """Операции без правил: три архетипа скоринга, ожидания считаются по той же формуле."""
    rows = []
    for i in range(140):
        bucket = rng.random()
        if bucket < 0.35:                       # высокий балл -> Q-HUMAN
            f = dict(senders=rng.randint(3, 4), ratio=rng.uniform(0.80, 0.95),
                     week=rng.uniform(0.60, 0.95), mult=rng.uniform(8, 25), small=1,
                     night=rng.choice([0, 1]), new=rng.choice([0, 1]), dormant=1,
                     diversity=rng.uniform(0.6, 1.0), payouts=rng.uniform(0.4, 0.9),
                     nonres=rng.choice([0, 1]))
        elif bucket < 0.70:                     # средний балл -> отложенный пересмотр
            f = dict(senders=rng.randint(2, 4), ratio=rng.uniform(0.45, 0.70),
                     week=rng.uniform(0.25, 0.50), mult=rng.uniform(3, 8), small=1,
                     night=rng.choice([0, 1]), new=rng.choice([0, 1]), dormant=0,
                     diversity=rng.uniform(0.2, 0.6), payouts=rng.uniform(0.1, 0.4), nonres=0)
        else:                                   # низкий балл -> CLEAR
            f = dict(senders=rng.randint(0, 1), ratio=rng.uniform(0.0, 0.20),
                     week=rng.uniform(0.0, 0.15), mult=rng.uniform(1.0, 2.0), small=1,
                     night=0, new=0, dormant=0, diversity=rng.uniform(0.0, 0.2),
                     payouts=0.0, nonres=0)
        seg = "ФИЗ" if rng.random() < 0.6 else "ЮР"
        rows.append(model_row(rng, used, "M", f, segment=seg,
                              note="скоринг модели, правило не сработало"))
    return rows


# ======================= DS5: нарушения контракта (FAIL) ===================== #
def gen_ds5(rng, used) -> list:
    rows = []

    def fail(tc, note, **kw):
        r = base_row(rng, used, "S", **kw)
        return put(r, expected_action="FAIL", expected_status="REJECTED",
                   test_case_id=tc, note=note)

    # T-FLK-01: amount = 0
    rows.append(fail("T-FLK-01", "нулевая сумма", amount="0.00"))
    # T-FLK-02: три знака после запятой
    for v in ("0.001", "150000.005", "9999.999", "123456.781", "50.001"):
        rows.append(fail("T-FLK-02", "три знака после запятой (%s)" % v, amount=v))
    # T-FLK-03: сумма выше 10^12
    rows.append(fail("T-FLK-03", "сумма 10^12 + 0.01", amount="1000000000000.01"))
    # T-FLK-05/06: валюта
    rows.append(fail("T-FLK-05", "валюта в нижнем регистре", currency="rub"))
    rows.append(fail("T-FLK-06", "валюта отсутствует", currency="__OMIT__"))
    # T-FLK-07/08: идентификатор операции
    rows.append(fail("T-FLK-07b", "identifier короче шаблона", operation_id="OP-123456789"))
    rows.append(fail("T-FLK-08", "префикс в нижнем регистре", operation_id="op-1234567890"))
    # T-FLK-14: раньше нижней границы
    rows.append(fail("T-FLK-14", "метка времени до 2026-01-01", timestamp="2025-12-31T23:59:59Z"))
    # T-FLK-16/17: условные связи source <-> risk_score
    r = fail("T-FLK-16", "risk_score при source=RULE", source="RULE", rule_code="1101",
             risk_score="0.81", econ_sense_missing=True)
    rows.append(r)
    rows.append(fail("T-FLK-17", "source=MODEL без risk_score", source="MODEL"))
    # T-FLK-18: риск-балл вне диапазона
    rows.append(fail("T-FLK-18a", "risk_score = 1.01", source="MODEL", risk_score="1.01"))
    rows.append(fail("T-FLK-18b", "risk_score = -0.01", source="MODEL", risk_score="-0.01"))
    # T-FLK-19: знак после максимальной даты
    rows.append(fail("T-FLK-19", "метка времени в будущем (2027)", timestamp="2027-01-01T00:00:00Z"))
    # T-FLK-21: rule_code при source=HUMAN
    rows.append(fail("T-FLK-21", "rule_code при source=HUMAN", source="HUMAN", rule_code="1101"))
    # T-FLK-22: длина кода правила
    rows.append(fail("T-FLK-22", "код правила из 3 символов", source="RULE", rule_code="110"))
    # T-FLK-23: source=RULE без rule_code
    rows.append(fail("T-FLK-23", "source=RULE без кода правила", source="RULE"))
    # T-FLK-25: идентификатор клиента
    rows.append(fail("T-FLK-25a", "client_id короче 8 символов", client_id="C-1234567"))
    rows.append(fail("T-FLK-25b", "client_id с неверным префиксом", client_id="X-12345678"))
    # T-FLK-26: лишнее поле
    r = fail("T-FLK-26", "лишнее поле extra (additionalProperties=false)")
    r["extra"] = "1"
    rows.append(r)
    # T-FLK-34: сумма как строка
    rows.append(fail("T-FLK-34", "amount передан строкой", amount="str:1000"))
    # T-FLK-35: метка времени без часовой зоны
    rows.append(fail("T-FLK-35", "метка времени без часовой зоны", timestamp="2026-12-21T10:00:00"))
    # пустой объект
    empty = blank_row()
    for col in ["operation_id", "timestamp", "amount", "currency", "client_id", "client_segment",
                "source", "operation_code", "direction", "cash_form",
                "counterparty_in_sanctions_list", "counterparty_in_cb_warning_list",
                "real_estate_flag"]:
        empty[col] = "__OMIT__"
    put(empty, expected_action="FAIL", expected_status="REJECTED", test_case_id="T-FLK-38",
        note="пустое сообщение: полный список нарушенных обязательных полей")
    rows.append(empty)
    # T-FLK-27 (дубликат): одна и та же операция дважды в пределах 24 часов
    dup_ts = rnd_ts(rng, NOW_CAP)
    dup_oid = op_id(rng, "S", used)
    first = base_row(rng, used, "S", operation_id=dup_oid, timestamp=dup_ts,
                     amount="150000.00")
    put(first, expected_action="PASS", expected_status="CLEAR", test_case_id="T-FLK-36a",
        note="первое появление операции")
    second = base_row(rng, used, "S", operation_id=dup_oid, timestamp=dup_ts,
                      amount="150000.00")
    put(second, expected_action="FAIL", expected_status="REJECTED", test_case_id="T-FLK-36b",
        note="повтор operation_id в окне 24 часов -> E-DUPLICATE")
    rows.extend([first, second])

    # массовые варианты типовых нарушений (для статистики ФЛК)
    for i in range(24):
        rows.append(fail("T-FLK-05-mass", "валюта в нижнем регистре (вариант %d)" % i,
                         currency=rng.choice(["rub", "Rub", "rUB", "usd", "eur"])))
    for i in range(12):
        rows.append(fail("T-FLK-08-mass", "неверный префикс идентификатора (вариант %d)" % i,
                         operation_id="OP-%s" % ("A" * rng.randint(1, 9))))
    for i in range(12):
        rows.append(fail("T-FLK-35-mass", "метка времени без часовой зоны (вариант %d)" % i,
                         timestamp=rnd_ts(rng, NOW_CAP)[:-1]))
    for i in range(10):
        rows.append(fail("T-FLK-25-mass", "короткий client_id (вариант %d)" % i,
                         client_id="C-%d" % rng.randint(100, 999999)))
    for i in range(8):
        rows.append(fail("T-FLK-02-mass", "три знака после запятой (вариант %d)" % i,
                         amount="%.3f" % rng.uniform(1000, 500000)))
    for i in range(8):
        rows.append(fail("T-FLK-06-mass", "валюта отсутствует (вариант %d)" % i,
                         currency="__OMIT__"))

    # T-FLK-24: синтаксически верный, но несуществующий код признака -> прикладной ФЛК
    r = fail("T-FLK-24", "код 9999 отсутствует в справочнике признаков (прикладной ФЛК)",
             source="RULE", rule_code="9999")
    rows.append(r)
    r = fail("T-FLK-24b", "код 1299 отсутствует в классификаторе подсистемы",
             source="RULE", rule_code="1299")
    rows.append(r)

    # чистые строки-наполнитель (чтобы доля FAIL была измерима)
    for i in range(12):
        r = base_row(rng, used, "S", amount="%.2f" % rng.uniform(20_000, 400_000),
                     monthly_turnover_avg="3000000.00", registration_age_days=1200)
        put(r, expected_action="PASS", expected_status="CLEAR", test_case_id="DS5-CLEAN",
            note="корректная операция в датасете нарушений")
        rows.append(r)
    return rows


# --------------------------------------------------------------------------- #
def write_csv(path: str, rows: list) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in COLUMNS})
    print("%-34s %5d строк" % (os.path.basename(path), len(rows)))


def main() -> None:
    rng = random.Random(SEED)
    used = set()
    write_csv(os.path.join(OUT_DIR, "ds1_clean.csv"), gen_ds1(rng, used))
    write_csv(os.path.join(OUT_DIR, "ds2_fan_cashout.csv"), gen_ds2(rng, used))
    write_csv(os.path.join(OUT_DIR, "ds3_boundary_flk.csv"), gen_ds3(rng, used))
    write_csv(os.path.join(OUT_DIR, "ds4_model_scores.csv"), gen_ds4(rng, used))
    write_csv(os.path.join(OUT_DIR, "ds5_schema_failures.csv"), gen_ds5(rng, used))
    print("seed=%d, генератор версии %s, стандартная библиотека Python" % (SEED, GEN_VERSION))


if __name__ == "__main__":
    main()
