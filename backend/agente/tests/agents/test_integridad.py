"""Huellas SHA-256: eventos, propuestas y programas; la aprobacion queda atada al contenido."""
import re

import pytest

from constructiq.domain.exceptions import StaleProposalError
from constructiq.domain.integrity import proposal_hash, schedule_hash
from constructiq.domain.models import ApprovalStatus, DisruptionEvent, EventType
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService, _legacy_fingerprint, fingerprint

FAST = EngineConfig(cp_time_s=30, hypothesis_cp_time_s=1, max_hypotheses=1, n_orders=4, workers=4,
                    cp_deterministic_time=0.5)
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def crane(i, at=0):
    return DisruptionEvent(id=i, type=EventType.RESOURCE_UNAVAILABLE, effective_h=at, evidence=["parte"],
                           confidence=0.9, magnitude={"resource_id": "grua", "start_h": at, "end_h": at + 300})


@pytest.fixture()
def svc():
    s = ReplanningService(build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1)), FAST)
    s.generate_baseline(time_s=1)
    return s


def _ok(prop):
    return next(a.id for a in prop.alternatives if a.approvable)


def test_huellas_completas_y_estables():
    e = crane("E1")
    assert HEX64.match(fingerprint(e)) and fingerprint(e) == fingerprint(e.model_copy())
    assert fingerprint(e) != fingerprint(crane("E1", at=1))


def test_registro_antiguo_de_16_hex_sigue_siendo_el_mismo_evento(svc):
    e = crane("E1")
    svc.submit_events([e], cut_h=0)
    svc.events["E1"].fingerprint = _legacy_fingerprint(e)  # como lo guardaba la version anterior
    svc.submit_events([e], cut_h=0)
    assert not any(h["action"] in ("evento_corregido", "correccion_bloqueada") for h in svc.history)


def test_aprobacion_registra_huellas_de_propuesta_y_programa(svc):
    prop = svc.submit_events([crane("E1")], cut_h=0)
    assert prop.status == ApprovalStatus.PROPOSED and HEX64.match(prop.content_hash)
    assert prop.content_hash == proposal_hash(prop)
    svc.approve(prop.id, _ok(prop), "jefe_obra", expected_hash=prop.content_hash)
    h = svc.history[-1]
    assert h["proposal_hash"] == prop.content_hash and h["schedule_hash"] == schedule_hash(svc.ws.approved)


def test_huella_distinta_o_contenido_alterado_no_se_aprueba(svc):
    prop = svc.submit_events([crane("E1")], cut_h=0)
    with pytest.raises(StaleProposalError, match="huella"):
        svc.approve(prop.id, _ok(prop), "jefe_obra", expected_hash="0" * 64)
    alt = next(a for a in prop.alternatives if a.approvable)
    alt.makespan_h -= 100  # alguien altera la propuesta guardada
    with pytest.raises(StaleProposalError, match="contenido"):
        svc.approve(prop.id, alt.id, "jefe_obra")
    assert svc.ws.project.version == 1


def test_propuesta_externa_reemplaza_las_vigentes_y_expone_proyectos(svc):
    """API pública para el puente de abastecimiento: sin tocar ``_proposal_projects``."""
    vieja = svc.submit_events([crane("G1")], cut_h=0)
    otro = ReplanningService(svc.ws.project.model_copy(deep=True), FAST)
    otro.ws.approved = svc.ws.approved.model_copy(deep=True)
    nueva = otro.submit_events([crane("G2", at=10)], cut_h=0)
    proyectos = otro.proposal_projects(nueva.id)
    assert set(proyectos) == {a.id for a in nueva.alternatives}
    assert svc.proposal_projects(nueva.id) == {}
    svc.register_external_proposal(nueva, proyectos, supersede_previous=True)
    assert svc.proposals[vieja.id].status == ApprovalStatus.SUPERSEDED
    assert svc.proposal_projects(nueva.id) == proyectos and nueva.content_hash == proposal_hash(nueva)
    alt = next(a for a in nueva.alternatives if a.approvable)
    svc.approve(nueva.id, alt.id, "jefe_obra", expected_hash=nueva.content_hash)
    assert svc.ws.project.version == 2
