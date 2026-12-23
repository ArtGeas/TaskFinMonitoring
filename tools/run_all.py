#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Единая точка запуска: схема -> датасеты -> тесты -> сводка приёмки.

Запуск из корня проекта:  python3 tools/run_all.py
Возвращает код 0, если все проверки пройдены.
"""

import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "src"))
DATASETS = ["ds1_clean", "ds2_fan_cashout", "ds3_boundary_flk",
            "ds4_model_scores", "ds5_schema_failures"]


def run(cmd, label):
    print("\n=== %s ===" % label)
    r = subprocess.run(cmd, cwd=ROOT, env=ENV, capture_output=True, text=True)
    sys.stdout.write(r.stdout)
    if r.returncode != 0:
        sys.stderr.write(r.stderr[-4000:])
    return r


def write_summary():
    """Формирует машинно-читаемый отчёт о выполнении критериев приёмки."""
    sys.path.insert(0, os.path.join(ROOT, "src"))
    from podft.pipeline import Pipeline
    from podft.validator import load_schema

    out = {"datasets": {}, "acceptance": {}}
    total_rows = 0
    suspicious_by_machine = 0
    for ds in DATASETS:
        pl = Pipeline()
        pl.schema = load_schema()
        stats = pl.run_rich_csv(os.path.join(ROOT, "data", "datasets", "%s.csv" % ds))
        codes = sorted({c for r in pl.results for c in r["rule_codes"]})
        suspicious_by_machine += sum(1 for d in pl.decisions if d["final_status"] == "SUSPICIOUS")
        total_rows += stats["total"]
        out["datasets"][ds] = {
            "rows": stats["total"], "PASS": stats.get("PASS", 0), "FAIL": stats.get("FAIL", 0),
            "ESCALATE": stats.get("ESCALATE", 0),
            "expected_status_hits": stats["by_status"],
            "mismatches": len(stats["mismatch"]),
            "fired_rule_codes": codes,
            "queues": pl.queues.depth(),
        }
    clean = out["datasets"]["ds1_clean"]
    fails = out["datasets"]["ds5_schema_failures"]
    # пропущенные нарушения: строки с expected_action=FAIL, которые не отклонены
    missed = 0
    import csv as _csv
    from podft.pipeline import build_message
    pl_ds5 = Pipeline()
    pl_ds5.schema = load_schema()
    with open(os.path.join(ROOT, "data", "datasets", "ds5_schema_failures.csv"),
              encoding="utf-8") as fh:
        for row in _csv.DictReader(fh):
            m, raw = build_message(row)
            rec = pl_ds5.process_message(m, raw)   # порядок строк важен: проверка дублей
            if (row.get("expected_action") or "").upper() == "FAIL" and rec.get("action") != "FAIL":
                missed += 1
    out["acceptance"] = {
        "total_rows": total_rows,
        "clean_rejects": clean["FAIL"],
        "clean_mismatches": clean["mismatches"],
        "failures_missed": missed,
        "suspicious_assigned_by_machine": suspicious_by_machine,
        "all_checks_passed": (clean["FAIL"] == 0 and clean["mismatches"] == 0
                              and missed == 0 and suspicious_by_machine == 0),
    }
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    with open(os.path.join(ROOT, "reports", "run_summary.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    print(json.dumps(out["acceptance"], ensure_ascii=False, indent=2))


def main():
    failures = []

    # 1. Схема и датасеты — пересоздаём (seed=42, воспроизводимо)
    run([sys.executable, "tools/generate_schema.py"], "1. Генерация JSON Schema")
    run([sys.executable, "tools/generate_datasets.py"], "2. Генерация датасетов (seed=42)")

    # 2. Прогон конвейера по каждому датасету
    for ds in DATASETS:
        r = run([sys.executable, "-m", "podft.pipeline",
                 "--dataset", "data/datasets/%s.csv" % ds], "3. Конвейер: %s" % ds)
        if r.returncode != 0:
            failures.append("конвейер: %s" % ds)

    # 3. Тест-план ФЛК и критерии приёмки
    r = run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], "4. Тесты (51 проверка)")
    if r.returncode != 0:
        failures.append("тесты")

    # 4. Сводка по кодам классификатора
    print("\n=== 5. Справочник признаков ===")
    res = subprocess.run([sys.executable, "-c",
                          "import sys; sys.path.insert(0,'src');"
                          "from podft.features import FEATURES;"
                          "print('кодов в классификаторе:', len(FEATURES));"
                          "print('коды:', ', '.join(sorted(FEATURES)))"],
                         cwd=ROOT, env=ENV, capture_output=True, text=True)
    print(res.stdout.strip())

    # 5. Файл итогов прогона для приёмки
    write_summary()
    print("Итоговый отчёт: reports/run_summary.json")

    print("\n" + "=" * 60)
    if failures:
        print("ПРОВЕРКИ НЕ ПРОЙДЕНЫ:", "; ".join(failures))
        return 1
    print("ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: схема, датасеты, тест-план, критерии приёмки")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
