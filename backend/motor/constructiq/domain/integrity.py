"""Huellas SHA-256 de contenido para trazabilidad (digest completo, 64 hex).

JSON canonico: claves ordenadas, sin espacios, UTF-8. Es una aproximacion a RFC 8785 (JCS):
no normaliza la representacion de numeros de punto flotante, que aqui casi no se usan (horas y
CLP son enteros). Una huella identifica contenido; NO autentica a quien aprueba ni hace inmutable
la base de datos (para eso harian falta HMAC o firmas con claves gestionadas).
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from constructiq.domain.models import Proposal, Schedule


def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def sha256_hex(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj)).hexdigest()


def schedule_hash(s: Schedule) -> str:
    """Programa exacto: version, modo e intervalo de cada actividad y unidades extra."""
    return sha256_hex({
        "project_version": s.project_version,
        "activities": sorted([a.activity_id, a.mode_id, a.start_h, a.end_h] for a in s.activities),
        "extra_units": dict(sorted(s.extra_units.items())),
    })


def proposal_hash(p: Proposal) -> str:
    """Contenido de la decision: lo que el jefe de obra ve y aprueba.

    Excluye lo que cambia sin alterar la decision (estado, traza, resumen, quien decidio).
    """
    return sha256_hex({
        "id": p.id,
        "project_id": p.project_id,
        "source_version": p.source_version,
        "event_ids": sorted(p.event_ids),
        "baseline_makespan_h": p.baseline_makespan_h,
        "passive_makespan_h": p.passive_makespan_h,
        "original_schedule": schedule_hash(p.original_schedule),
        "recommended_id": p.recommended_id,
        "state_snapshot": dict(sorted(p.state_snapshot.items())),
        "alternatives": [{
            "id": a.id, "label": a.label, "schedule": schedule_hash(a.schedule),
            "makespan_h": a.makespan_h, "cost_clp": a.cost_clp, "approvable": a.approvable,
            "missing_evidence": sorted(a.missing_evidence),
            "cost_known": a.economics.get("cost_known", True),
            "verification": a.schedule.verification_status.value,
        } for a in sorted(p.alternatives, key=lambda a: a.id)],
    })
