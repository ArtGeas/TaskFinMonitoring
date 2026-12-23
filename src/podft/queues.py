# -*- coding: utf-8 -*-
"""Очереди обработки: Q-RULE, Q-MODEL, Q-HUMAN.

Параметры очередей (зафиксированы в проектном документе):

очередь   приоритет            TTL          SLA взятия       при истечении TTL
Q-RULE    1 (группа 22) — 9    24 ч         2 ч              эскалация в Q-HUMAN + доклад ПВК
Q-MODEL   3 — 7                72 ч         8 ч              REVIEW_LATER -> CLEAR; Q-HUMAN -> перенос
Q-HUMAN   1 — 5                60 ч (3 раб. дня) 60 ч       блокировка операции, ФЭС по решению
                                                              уполномоченного лица, акт о нарушении SLA

Приоритет: 1 — высший. Для Q-RULE приоритет = min по кодам сработавших признаков,
группа 22 (финансирование терроризма) всегда получает 1.
"""

from __future__ import annotations

import heapq
import itertools
import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

Q_RULE = "Q-RULE"
Q_MODEL = "Q-MODEL"
Q_HUMAN = "Q-HUMAN"

QUEUE_PARAMS: Dict[str, Dict[str, Any]] = {
    Q_RULE: {
        "ttl_hours": 24, "pickup_sla_hours": 2, "priority_range": (1, 9),
        "on_ttl_expiry": "ESCALATE_TO_Q_HUMAN",
        "message_format": ("operation_id, timestamp, rule_codes[], group_max, amount, currency, "
                           "client_id, segment, hit_at, trace_id"),
    },
    Q_MODEL: {
        "ttl_hours": 72, "pickup_sla_hours": 8, "priority_range": (3, 7),
        "on_ttl_expiry": "REVIEW_LATER->CLEAR; Q-HUMAN->RESEND_WITH_OVERDUE_FLAG",
        "message_format": ("operation_id, risk_score, model_id, model_version, features{}, "
                           "route, conflict, scored_at, trace_id"),
    },
    Q_HUMAN: {
        "ttl_hours": 60, "pickup_sla_hours": 60, "priority_range": (1, 5),
        "on_ttl_expiry": "BLOCK_OPERATION + ACT_OF_SLA_BREACH (п. 9 ст. 7 N 115-ФЗ)",
        "message_format": ("case_id, operation_id, origin(Q-RULE|Q-MODEL|CONFLICT|SLA_TIMEOUT), "
                           "rule_codes[], risk_score, conflict, assigned_to, due_at, trace_id"),
    },
}


@dataclass
class QueueMessage:
    queue: str
    operation_id: str
    priority: int                       # 1 — высший
    enqueued_at: str
    ttl_hours: float
    payload: Dict[str, Any] = field(default_factory=dict)
    state: str = "QUEUED"               # QUEUED | IN_WORK | DONE | EXPIRED | RESENT

    def to_json_dict(self) -> Dict[str, Any]:
        return asdict(self)


class QueueSet:
    """Три очереди с приоритетами, TTL и обработкой просрочек."""

    def __init__(self, now: Optional[datetime] = None):
        self._pools: Dict[str, List[tuple]] = {q: [] for q in QUEUE_PARAMS}
        self._msgs: Dict[str, QueueMessage] = {}
        self._seq = itertools.count()
        self.events: List[Dict[str, Any]] = []
        self.now = now or datetime.now(timezone.utc)

    # ------------------------------------------------------------- постановка
    def put(self, queue: str, operation_id: str, priority: int,
            payload: Optional[Dict[str, Any]] = None, msg_id: Optional[str] = None) -> QueueMessage:
        params = QUEUE_PARAMS[queue]
        lo, hi = params["priority_range"]
        priority = max(lo, min(hi, int(priority)))
        mid = msg_id or "%s:%s:%d" % (queue, operation_id, next(self._seq))
        msg = QueueMessage(queue=queue, operation_id=operation_id, priority=priority,
                           enqueued_at=self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                           ttl_hours=params["ttl_hours"], payload=payload or {})
        self._msgs[mid] = msg
        heapq.heappush(self._pools[queue], (priority, next(self._seq), mid))
        self.events.append({"event": "ENQUEUE", "id": mid, "queue": queue,
                            "priority": priority})
        return msg

    # ------------------------------------------------------------ извлечение
    def get(self, queue: str) -> Optional[QueueMessage]:
        pool = self._pools[queue]
        while pool:
            _, _, mid = heapq.heappop(pool)
            msg = self._msgs.get(mid)
            if msg and msg.state == "QUEUED":
                msg.state = "IN_WORK"
                self.events.append({"event": "PICKUP", "id": mid, "queue": queue})
                return msg
        return None

    def complete(self, msg_id: str, decision: str, decided_by: str = "") -> None:
        msg = self._msgs.get(msg_id)
        if not msg:
            return
        msg.state = "DONE"
        self.events.append({"event": "COMPLETE", "id": msg_id, "decision": decision,
                            "decided_by": decided_by})

    # ------------------------------------------------------ обслуживание TTL
    def expire_due(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Проверка TTL; возвращает список событий эскалации/автоотказа."""
        now = now or self.now
        actions: List[Dict[str, Any]] = []
        for mid, msg in list(self._msgs.items()):
            if msg.state not in ("QUEUED", "IN_WORK"):
                continue
            enq = datetime.strptime(msg.enqueued_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            if now >= enq + timedelta(hours=msg.ttl_hours):
                action = QUEUE_PARAMS[msg.queue]["on_ttl_expiry"]
                msg.state = "EXPIRED"
                rec = {"id": mid, "queue": msg.queue, "operation_id": msg.operation_id,
                       "action": action, "at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
                actions.append(rec)
                if msg.queue != Q_HUMAN:      # из Q-RULE/Q-MODEL — эскалация в Q-HUMAN
                    esc = dict(msg.payload)
                    esc["origin"] = "SLA_TIMEOUT"
                    self.put(Q_HUMAN, msg.operation_id, 1, esc)
                    rec["escalated_to"] = Q_HUMAN
                else:
                    rec["block_operation"] = True
                self.events.append({"event": "TTL_EXPIRED", **rec})
        return actions

    # ----------------------------------------------------------------- сводки
    def depth(self) -> Dict[str, int]:
        out = {}
        for q, pool in self._pools.items():
            out[q] = sum(1 for _, _, mid in pool
                         if self._msgs[mid].state in ("QUEUED", "IN_WORK"))
        return out

    def dump(self) -> str:
        return json.dumps([m.to_json_dict() for m in self._msgs.values()],
                          ensure_ascii=False, indent=2)
