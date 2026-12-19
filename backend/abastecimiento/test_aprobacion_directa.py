"""Integracion motor + abastecimiento: ninguna ruta de aprobacion aplica una propuesta vencida."""
import pytest

from constructiq.adapters.caso_base_adapter import build_from_caso_base
from constructiq.domain.exceptions import StaleProposalError
from constructiq.domain.models import ApprovalStatus
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService
from .caso import cargar
from .integracion import Integracion, desde_programa
from .inventario import Corte
from .modelos import AtrasoDespacho


@pytest.fixture()
def puente():
    datos = cargar()
    datos["demo"]["pisos_tipo"] = 2
    proyecto, _, _ = build_from_caso_base(datos)
    motor = ReplanningService(proyecto, EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1, max_hypotheses=1))
    motor.generate_baseline(time_s=2)
    svc = desde_programa(motor.ws, datos)
    p = Integracion(motor, svc, datos)
    # Inventario conocido (corte del dia, 0 kg con referencia): sin el, abastecimiento pide evidencia.
    svc.inventario.registrar(svc, Corte(version_base=len(svc.inventario.historial), fecha=svc.hoy,
                                        fisico_kg=0, certificado_kg=0, reservas_kg={},
                                        evidencia_bodega="SIM-BOD", evidencia_calidad="SIM-CAL"))
    svc.registrar(AtrasoDespacho(lote_id="AC-P2", fecha=svc.hoy, dias=14))
    r = p.proponer({"AC-P2": ["SIM"]}, 10)
    assert r["estado"] == "PROPOSED"
    return p, r["propuesta"]


def _cambiar_bodega(svc):
    svc.inventario.registrar(svc, Corte(version_base=len(svc.inventario.historial), fecha=svc.hoy,
                                        fisico_kg=5000, certificado_kg=5000, reservas_kg={},
                                        evidencia_bodega="B", evidencia_calidad="C"))


def test_aprobacion_directa_al_motor_tambien_vence(puente):
    p, prop = puente
    alt = next(a for a in prop.alternatives if a.approvable)
    assert "logistics" in prop.state_snapshot
    _cambiar_bodega(p.abastecimiento)
    with pytest.raises(StaleProposalError, match="logistics"):
        p.motor.approve(prop.id, alt.id, "jefe_obra")
    assert prop.status == ApprovalStatus.EXPIRED and p.motor.ws.project.version == 1


def test_aprobacion_por_el_puente_sigue_funcionando(puente):
    p, prop = puente
    alt = next(a for a in prop.alternatives if a.approvable)
    p.aprobar(prop.id, alt.id, "jefe_obra")
    assert p.motor.ws.project.version == 2 and p.version == 2
