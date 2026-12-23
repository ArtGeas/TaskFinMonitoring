# -*- coding: utf-8 -*-
"""Движок правил детектирования необычных операций.

Принципы (см. проектный документ, раздел "Разграничение решений"):

1. Правило срабатывает только на детерминированный признак из перечня
   (код + порог + сравнение с константой). Правило не обучается и не имеет весов.
2. Правило не присваивает статус "подозрительная операция" — оно помечает
   операцию как необычную (UNUSUAL) или как кандидата на подозрительность
   (SUSPICIOUS_CANDIDATE для группы 22) и ставит в очередь Q-RULE.
3. При конфликте правила и модели решение принимается в пользу правила.

Каждое правило возвращает код признака из справочника FEATURES либо None.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from .codes import (MANDATORY_CONTROL_THRESHOLD_RUB,
                    REAL_ESTATE_AGENT_THRESHOLD_RUB,
                    REAL_ESTATE_BANK_THRESHOLD_RUB)
from .features import KO, LEASE, NOTARY, REALESTATE, TELECOM, Feature, FEATURES

# --------------------------------------------------------------------------- #
# вспомогательные функции
def _f(op: Dict[str, Any], key: str, default: float = 0.0) -> float:
    try:
        v = op.get(key, default)
        return float(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _b(op: Dict[str, Any], key: str) -> bool:
    v = op.get(key)
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "да", "y", "yes")
    return bool(v)


def _seg(op: Dict[str, Any]) -> str:
    return (op.get("client_segment") or "").strip().upper()


def _is_individual(op: Dict[str, Any]) -> bool:
    return _seg(op) == "ФИЗ"


def _cash_out(op: Dict[str, Any]) -> bool:
    return _b(op, "cash_form") and (op.get("direction") or "OUT").upper() == "OUT"


# --------------------------------------------------------------------------- #
# правила: сигнатура f(op, profile, ctx) -> Optional[str]
def r1101(op, prof, ctx):
    """1101 — нет очевидного экономического смысла / несоответствие деятельности."""
    if _b(op, "econ_sense_missing") or _b(op, "agreement_mismatch"):
        return "1101"
    return None


def r1103(op, prof, ctx):
    """1103 — дробление платежей ради обхода обязательного контроля."""
    same_day_count = int(_f(op, "same_payee_ops_today"))
    same_day_sum = _f(op, "same_payee_sum_today")
    if same_day_count >= 3 and _f(op, "amount") < MANDATORY_CONTROL_THRESHOLD_RUB \
            and same_day_sum >= MANDATORY_CONTROL_THRESHOLD_RUB:
        return "1103"
    return None


def r1187(op, prof, ctx):
    """1187 — отклонение суммы от рыночной цены в 2 и более раза."""
    ratio = _f(op, "market_price_ratio", 1.0)
    if ratio > 0 and (ratio >= 2.0 or ratio <= 0.5):
        return "1187"
    return None


def r1206(op, prof, ctx):
    """1206 — признаки обналичивания бюджетных средств."""
    if _b(op, "budget_source") and _cash_out(op) and _f(op, "cash_out_24h_ratio") >= 0.8:
        return "1206"
    if _b(op, "budget_source") and _b(op, "transit_character") and _seg(op) in ("ЮР", "ИП"):
        return "1206"
    return None


def r1402(op, prof, ctx):
    """1402 — крупные зачисления на 'спящий' счёт с последующим снятием/выводом."""
    dormant = bool(prof and getattr(prof, "dormancy_flag_90d", False)) or _b(op, "dormant_90d")
    if dormant and _f(op, "inflow_sum_1d") + _f(op, "amount") >= 3_000_000 \
            and (_cash_out(op) or _b(op, "outflow_other_bank_same_day")):
        return "1402"
    return None


def r1406(op, prof, ctx):
    """1406 — нехарактерный рост поступлений с быстрым выводом."""
    avg_daily = (getattr(prof, "monthly_turnover_avg", 0.0) / 20.0) if prof else 0.0
    baseline = max(avg_daily, 1.0)
    if _f(op, "inflow_sum_1d") >= 5 * baseline and _f(op, "outflow_lag_days", 99) <= 3:
        return "1406"
    return None


def r1411(op, prof, ctx):
    """1411 — веер: зачисления от множества третьих лиц и снятие наличных."""
    senders = int(_f(op, "distinct_senders_1d",
                     getattr(prof, "distinct_senders_1d", 0) if prof else 0))
    inflow = _f(op, "inflow_sum_1d", getattr(prof, "inflow_sum_1d", 0.0) if prof else 0.0)
    if _is_individual(op) and senders >= 5 and inflow >= 300_000 \
            and _f(op, "cash_out_24h_ratio") >= 0.8 and not _b(op, "wage_payment"):
        return "1411"
    return None


def r1414(op, prof, ctx):
    """1414 — транзитные операции юридического лица (2 и более условий)."""
    if _seg(op) not in ("ЮР", "ИП"):
        return None
    cond = 0
    age = _f(op, "registration_age_days", getattr(prof, "registration_age_days", -1) or -1)
    capital = _f(op, "authorized_capital_rub", getattr(prof, "authorized_capital_rub", -1) or -1)
    if 0 <= age <= 180 and 0 <= capital < 500_000:
        cond += 1
    if _f(op, "outflow_lag_days", 99) <= 3:
        cond += 1
    tax_share = _f(op, "tax_share", getattr(prof, "tax_share", 0.0) or 0.0)
    if tax_share < 0.005:
        cond += 1
    if _b(op, "no_hoz_operations"):
        cond += 1
    if _b(op, "transit_character") and cond >= 2:
        return "1414"
    return None


def r1425(op, prof, ctx):
    """1425 — отсутствие связи между основаниями приходов и расходов."""
    if _seg(op) in ("ЮР", "ИП") and _f(op, "purpose_match_share", 1.0) < 0.2:
        return "1425"
    return None


def r1428(op, prof, ctx):
    """1428 — снятие наличных с корпоративного электронного средства платежа."""
    if not (_b(op, "corporate_card") and _cash_out(op)):
        return None
    share = _f(op, "cash_share_week", getattr(prof, "cash_share_week", 0.0) or 0.0)
    extra = 0
    if share >= 0.30:
        extra += 1
    if _f(op, "single_cash_amount_ceiling_hit", 0) >= 1:
        extra += 1
    if _b(op, "end_of_day_withdrawal"):
        extra += 1
    if int(_f(op, "corporate_cards_count")) >= 3:
        extra += 1
    if _b(op, "counterparty_transit_flags"):
        extra += 1
    if extra >= 2:
        return "1428"
    return None


def r1429(op, prof, ctx):
    """1429 — безналичная компенсация неучтённой торговой выручки (безнал юрлица)."""
    if (op.get("counterparty_type") or "").upper() == "ТОРГОВАЯ_ОРГАНИЗАЦИЯ" \
            and _b(op, "cash_compensation_suspect") and not _b(op, "corporate_card"):
        return "1429"
    return None


def r1430(op, prof, ctx):
    """1430 — снятие физлицом наличных, ранее поступивших от юридического лица."""
    basis = (op.get("economic_basis") or "").strip()
    justified = {"КРЕДИТ", "ЗАРПЛАТА", "ЧАСТНАЯ_ПРАКТИКА", "НПД", "ДИВИДЕНДЫ", "АЛИМЕНТЫ",
                 "ПЕНСИЯ", "СТИПЕНДИЯ", "СОЦВЫПЛАТА", "СТРАХОВОЕ_ВОЗМЕЩЕНИЕ", "СУДЕБНЫЙ_АКТ"}
    if _is_individual(op) and _cash_out(op) and _b(op, "inflow_from_legal_entity") \
            and _f(op, "cash_out_24h_ratio") >= 0.8 and basis.upper() not in justified:
        return "1430"
    return None


def r1432(op, prof, ctx):
    """1432 — наличные на закупку лома драгоценных металлов."""
    if (op.get("purpose") or "").upper() != "ЛОМ_ДРАГМЕТАЛЛОВ":
        return None
    if _f(op, "scrap_cash_share") > 0.30 or _f(op, "cash_out_1d") > 3_000_000:
        return "1432"
    return None


def r1433(op, prof, ctx):
    """1433 — регулярные списания со счёта юридического лица на счета физических лиц."""
    cnt30 = int(_f(op, "payouts_to_individuals_count_30d"))
    share = _f(op, "payouts_to_individuals_share")
    if _seg(op) in ("ЮР", "ИП") and not _b(op, "wage_payment") \
            and cnt30 >= 10 and share >= 0.30:
        return "1433"
    return None


def r1434(op, prof, ctx):
    """1434 — покупка корпоративной картой у организации наличной торговли."""
    if _b(op, "corporate_card") and (op.get("channel") or "").upper() in ("POS", "ИНТЕРНЕТ") \
            and (op.get("counterparty_type") or "").upper() == "ТОРГОВАЯ_ОРГАНИЗАЦИЯ" \
            and _b(op, "cash_compensation_suspect"):
        return "1434"
    return None


def r2201(op, prof, ctx):
    """2201/2202/2290 — совпадение с Перечнем Росфинмониторинга (ФТ, приоритет 1)."""
    if _b(op, "rospf_list_hit") or (prof and getattr(prof, "in_rospf_sanction_list", False)):
        return "2201"
    return None


def r2250(op, prof, ctx):
    """2250 — индикаторы ФТ, доведенные уполномоченным органом."""
    if _b(op, "ft_indicator_hit") or (prof and getattr(prof, "ft_indicator_hit", False)):
        return "2250"
    return None


def r2301(op, prof, ctx):
    """2301 — клиент включён в предупредительный список Банка России."""
    if _b(op, "client_in_cb_warning_list") or (prof and getattr(prof, "in_cb_warning_list", False)):
        return "2301"
    return None


def r2303(op, prof, ctx):
    """2303 — контрагент включён в предупредительный список Банка России."""
    if _b(op, "counterparty_in_cb_warning_list"):
        return "2303"
    return None


def r3406(op, prof, ctx):
    """3406 — передача прав собственности третьему лицу по завершении лизинга."""
    if ctx.get("subject") == LEASE and _b(op, "lease_finished") and _b(op, "transferee_is_third_party"):
        return "3406"
    return None


def r3502(op, prof, ctx):
    """3502 — цена сделки с недвижимостью отличается от рыночной в 2 и более раз."""
    if ctx.get("subject") != REALESTATE or not _b(op, "real_estate_flag"):
        return None
    ratio = _f(op, "market_price_ratio", 1.0)
    if ratio > 0 and (ratio >= 2.0 or ratio <= 0.5):
        return "3502"
    return None


def r3505(op, prof, ctx):
    """3505 — сделка с недвижимостью с участием нерезидента."""
    if ctx.get("subject") == REALESTATE and _b(op, "real_estate_flag") and _b(op, "nonresident_party"):
        return "3505"
    return None


def r4215(op, prof, ctx):
    """4215 — перевод с SIM-карты, которой пользуется третье лицо."""
    if ctx.get("subject") == TELECOM and _b(op, "sim_used_by_third_party"):
        return "4215"
    return None


def r4612(op, prof, ctx):
    """4612 — удостоверение доверенности на открытие счетов и распоряжение средствами."""
    if ctx.get("subject") == NOTARY and str(op.get("document_code")) == "83" \
            and (op.get("document_purpose") or "").upper() == "ОТКРЫТИЕ_СЧЕТОВ":
        return "4612"
    return None


RULES: List[Callable[..., Optional[str]]] = [
    r2201, r2250,                      # группа 22 — высший приоритет
    r2301, r2303, r1206,
    r1402, r1411, r1414, r1428, r1429, r1430, r1432, r1433, r1434,
    r1101, r1103, r1406, r1425, r1187,
    r3406, r3502, r3505, r4215, r4612,
]


@dataclass
class RuleHit:
    codes: List[str]
    features: List[Feature]

    @property
    def priority(self) -> int:
        return min((f.priority for f in self.features), default=9)

    @property
    def has_ft(self) -> bool:
        return any(f.group == "22" for f in self.features)


def evaluate_rules(op: Dict[str, Any], prof, ctx: Dict[str, Any]) -> RuleHit:
    """Прогон операции через все применимые правила. Возвращает коды сработавших признаков."""
    subject = ctx.get("subject", KO)
    hits: List[str] = []
    for fn in RULES:
        try:
            code = fn(op, prof, ctx)
        except Exception:      # noqa: BLE001 — правило не должно ронять конвейер
            code = None
        if code and code not in hits and code in FEATURES and subject in FEATURES[code].subjects:
            hits.append(code)
    return RuleHit(codes=hits, features=[FEATURES[c] for c in hits])


def mandatory_control_flags(op: Dict[str, Any], subject: str) -> Dict[str, Any]:
    """Прикладной контроль порогов обязательного контроля (ст. 6 N 115-ФЗ, приказ N 13)."""
    amount = _f(op, "amount")
    currency = (op.get("currency") or "").strip().upper()
    out: Dict[str, Any] = {}
    if currency == "RUB":
        out["mandatory_control"] = amount >= MANDATORY_CONTROL_THRESHOLD_RUB
        if _b(op, "real_estate_flag"):
            threshold = (REAL_ESTATE_BANK_THRESHOLD_RUB if subject == KO
                         else REAL_ESTATE_AGENT_THRESHOLD_RUB)
            out["real_estate_threshold"] = amount > threshold
    return out
