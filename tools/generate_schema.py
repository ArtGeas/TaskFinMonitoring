#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Генератор контракта сообщения об операции: schema/operation_message.schema.json.

Запуск:  python3 tools/generate_schema.py
Схема — JSON Schema Draft-07 ($schema обязателен). Верхняя граница timestamp
фиксируется в момент генерации как "текущее время + 5 минут"; при загрузке в
конвейере (podft.validator.load_schema) она обновляется до живого значения.
"""

import json
import os
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "schema", "operation_message.schema.json")

BOOL_DERIVED = [
    "wage_payment", "budget_source", "transit_character", "dormant_90d",
    "outflow_other_bank_same_day", "no_hoz_operations", "corporate_card",
    "end_of_day_withdrawal", "counterparty_transit_flags", "cash_compensation_suspect",
    "inflow_from_legal_entity", "rospf_list_hit", "ft_indicator_hit",
    "client_in_cb_warning_list", "counterparty_in_cb_warning_list", "lease_finished",
    "transferee_is_third_party", "nonresident_party", "sim_used_by_third_party",
    "real_estate_flag", "econ_sense_missing", "agreement_mismatch",
]
NUM_DERIVED = [
    "distinct_senders_1d", "inflow_sum_1d", "cash_out_24h_ratio", "cash_out_1d",
    "market_price_ratio", "outflow_lag_days", "tax_share", "purpose_match_share",
    "cash_share_week", "corporate_cards_count", "single_cash_amount_ceiling_hit",
    "payouts_to_individuals_count_30d", "payouts_to_individuals_share",
    "scrap_cash_share", "registration_age_days", "authorized_capital_rub",
    "same_payee_ops_today", "same_payee_sum_today", "new_counterparties_30d",
    "monthly_turnover_avg",
]


def build_schema(max_ts: str) -> dict:
    props = {
        "operation_id": {
            "type": "string",
            "pattern": "^OP-[A-Z0-9]{10}$",
            "description": "Идентификатор операции источника данных.",
        },
        "timestamp": {
            "type": "string",
            "format": "date-time",
            "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$",
            "minimum": "2026-01-01T00:00:00Z",
            "maximum": max_ts,
            "description": "Момент операции, ISO 8601 с часовой зоной; не позже now+5 мин.",
        },
        "amount": {
            "type": "number",
            "exclusiveMinimum": 0,
            "maximum": 10 ** 12,
            "multipleOf": 0.01,
            "description": "Сумма операции, не более 2 знаков после запятой.",
        },
        "currency": {"enum": ["RUB", "USD", "EUR"]},
        "client_id": {"type": "string", "minLength": 10, "maxLength": 22,
                      "pattern": "^C-[0-9A-Z]{8,20}$",
                      "description": "Идентификатор клиента: префикс C- и 8-20 знаков."},
        "source": {"enum": ["FEED", "RULE", "MODEL", "HUMAN"]},
        "risk_score": {"type": "number", "minimum": 0, "maximum": 1},
        "rule_code": {"type": "string", "pattern": "^[0-9]{4}$"},
        "counterparty_in_sanctions_list": {"type": "boolean"},
        "client_segment": {"enum": ["ФИЗ", "ЮР", "ИП"]},
        "operation_code": {"type": "string", "pattern": "^[0-9]{4}$"},
        "direction": {"enum": ["IN", "OUT"]},
        "cash_form": {"type": "boolean"},
        "counterparty_id": {"type": "string"},
        "counterparty_segment": {"enum": ["ФИЗ", "ЮР", "ИП", ""]},
        "counterparty_type": {"type": "string"},
        "counterparty_country": {"type": "string"},
        "economic_basis": {"type": "string"},
        "purpose": {"type": "string"},
        "channel": {"type": "string"},
        "document_code": {"type": "string"},
        "document_purpose": {"type": "string"},
        "nonresident": {"type": "string"},
    }
    for name in BOOL_DERIVED:
        props[name] = {"type": "boolean"}
    for name in NUM_DERIVED:
        props[name] = {"type": "number"}

    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "$id": "https://example.local/schemas/podft/operation_message-1.0.json",
        "title": "Сообщение об операции, поступающее в подсистему детектирования (115-ФЗ)",
        "type": "object",
        "required": ["operation_id", "timestamp", "amount", "currency", "client_id",
                     "source", "counterparty_in_sanctions_list"],
        "additionalProperties": False,
        "properties": props,
        "allOf": [
            {
                # FEED — первичное сообщение из_source_ABS: ни кода, ни балла нет
                "if": {"properties": {"source": {"const": "FEED"}}, "required": ["source"]},
                "then": {"not": {"anyOf": [{"required": ["rule_code"]},
                                           {"required": ["risk_score"]}]}},
            },
            {
                "if": {"properties": {"source": {"const": "MODEL"}}, "required": ["source"]},
                "then": {"required": ["risk_score"],
                         "not": {"anyOf": [{"required": ["rule_code"]}]}},
            },
            {
                "if": {"properties": {"source": {"const": "RULE"}}, "required": ["source"]},
                "then": {"required": ["rule_code"],
                         "not": {"anyOf": [{"required": ["risk_score"]}]}},
            },
            {
                "if": {"properties": {"source": {"const": "HUMAN"}}, "required": ["source"]},
                "then": {"not": {"anyOf": [{"required": ["rule_code"]},
                                           {"required": ["risk_score"]}]}},
            },
        ],
    }


def main() -> None:
    now = datetime.now(timezone.utc)
    max_ts = (now + timedelta(seconds=300)).strftime("%Y-%m-%dT%H:%M:%SZ")
    schema = build_schema(max_ts)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(schema, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print("записано:", OUT, "timestamp.maximum =", max_ts)


if __name__ == "__main__":
    main()
