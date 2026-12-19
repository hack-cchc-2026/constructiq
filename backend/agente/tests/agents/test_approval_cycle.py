"""Ciclo de aprobacion con estado externo: inventario que cambia, segundo imprevisto tras aprobar."""
import pytest

from constructiq.agents.logistics_port import SimulatedLogisticsAdapter
from constructiq.domain.exceptions import StaleProposalError
from constructiq.domain.models import ApprovalStatus, DisruptionEvent, EventType
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService

FAST = EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1, n_orders=4, epsilon_steps_h=(48,), max_hypotheses=1)


class ExternalPort(SimulatedLogisticsAdapter):
    """Puerto externo (como el de abastecimiento): lee el proyecto vigente del workspace y
    expone la version de su inventario."""

    def __init__(self, ws):
        self.ws = ws
        self.inventory_version = 0
        self.changes = []

    @property
    def project(self):
        return self.ws.project

    def state_version(self):
        return self.inventory_version

    def on_project_changed(self, project, schedule):
        self.changes.append(project.version)


def crane(i, at, dur=30):
    return DisruptionEvent(id=i, type=EventType.RESOURCE_UNAVAILABLE, effective_h=at, evidence=["parte"],
                           confidence=0.9, magnitude={"resource_id": "grua", "start_h": at, "end_h": at + dur})


@pytest.fixture()
def svc():
    s = ReplanningService(build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1)), FAST)
    s.generate_baseline(time_s=1)
    s.ws.logistics = ExternalPort(s.ws)
    return s


def _approvable(prop):
    return next(a.id for a in prop.alternatives if a.approvable)


def test_inventory_change_before_approval_expires_proposal(svc):
    prop = svc.submit_events([crane("E1", 0)], cut_h=0)
    assert prop.status == ApprovalStatus.PROPOSED and prop.state_snapshot["logistics"] == "0"
    svc.ws.logistics.inventory_version = 1  # bodega registra una reserva
    with pytest.raises(StaleProposalError, match="logistics"):
        svc.approve(prop.id, _approvable(prop), "jefe_obra")
    assert prop.status == ApprovalStatus.EXPIRED and svc.ws.project.version == 1


def test_registered_source_and_unavailable_source(svc):
    state = {"v": 0}
    svc.register_state_source("inventario", lambda: state["v"])
    prop = svc.submit_events([crane("E1", 0)], cut_h=0)
    state["v"] = None
    svc.state_sources["inventario"] = lambda: 1 / 0  # la fuente no responde
    with pytest.raises(StaleProposalError, match="no se pudo confirmar"):
        svc.approve(prop.id, _approvable(prop), "jefe_obra")
    assert prop.status == ApprovalStatus.PROPOSED  # no vence: se puede reintentar
    svc.state_sources["inventario"] = lambda: 0
    svc.approve(prop.id, _approvable(prop), "jefe_obra")
    assert svc.ws.project.version == 2


def test_state_change_during_calculation_supersedes(svc):
    calls = {"n": 0}

    def moving():
        calls["n"] += 1
        return calls["n"]
    svc.register_state_source("inventario", moving)
    prop = svc.submit_events([crane("E1", 0)], cut_h=0)
    assert prop.status == ApprovalStatus.SUPERSEDED


def test_reject_keeps_program(svc):
    before = svc.ws.approved
    prop = svc.submit_events([crane("E1", 0)], cut_h=0)
    svc.reject(prop.id, "jefe_obra", "prefiero esperar")
    assert svc.ws.approved is before and svc.ws.project.version == 1


def test_second_incident_after_approval_uses_updated_state(svc):
    port = svc.ws.logistics
    seen = []
    svc.on_approved(lambda info: seen.append(info["version"]))
    svc.on_approved(lambda info: 1 / 0)  # un suscriptor que falla no revierte la aprobacion
    p1 = svc.submit_events([crane("E1", 0)], cut_h=0)
    new = svc.approve(p1.id, _approvable(p1), "jefe_obra")
    assert svc.ws.logistics is port and port.changes == [2] and seen == [2]
    assert any(h["action"] == "listener_error" for h in svc.history)
    cut = 100
    p2 = svc.submit_events([crane("E2", cut, dur=300)], cut_h=cut)
    assert p2.status == ApprovalStatus.PROPOSED and p2.source_version == 2
    assert p2.original_schedule == new
    rec = next(a for a in p2.alternatives if a.id == p2.recommended_id)
    assert rec.schedule.verification_status.value == "PASSED"
    # lo ejecutado antes del segundo corte queda congelado segun el programa aprobado en v2
    frozen = {s.activity_id: s for s in rec.schedule.activities if s.fixed}
    ref = new.by_id()
    assert frozen and all(s.start_h == ref[aid].start_h for aid, s in frozen.items())
    svc.approve(p2.id, rec.id, "jefe_obra")
    assert svc.ws.project.version == 3 and port.changes == [2, 3]


def test_simulated_adapter_is_rebuilt_after_approval():
    s = ReplanningService(build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1)), FAST)
    s.generate_baseline(time_s=1)
    old = s.ws.logi()
    p = s.submit_events([crane("E1", 0)], cut_h=0)
    s.approve(p.id, _approvable(p), "u")
    assert s.ws.logi() is not old and s.ws.logi().project is s.ws.project
