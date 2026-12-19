"""Un documento de calidad no acredita la recepción física."""
from datetime import datetime, time, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from . import reglas
from .api import crear_app
from .caso import servicio_base
from .logistica import informe
from .modelos import (AtrasoDespacho, CertificadoEmitido, EnsayoRechazado,
                      EstadoLote, Llegada, ReposicionConfirmada)

USO = timedelta(days=reglas.DIAS_HASTA_USO_CERTIFICADO)  # el acero se usa el día siguiente a liberarse


def test_certificado_anticipado_con_atraso_conserva_alerta_y_espera_recepcion():
    svc = servicio_base()
    svc.auto_avance = False
    lote = svc.lote("AC-P2")
    hoy = svc.hoy
    svc.registrar(AtrasoDespacho(lote_id=lote.id, fecha=hoy, dias=14))
    with TestClient(crear_app(svc)) as cliente:
        def fila():
            return next(f for f in cliente.get("/abastecimiento/lotes").json() if f["id"] == lote.id)

        respuesta = cliente.post("/abastecimiento/novedades", json=dict(
            tipo="certificado_emitido", lote_id=lote.id, fecha=hoy.isoformat()))
        assert respuesta.status_code == 200
        assert all(e["estado_alerta"] != "resuelta" for e in respuesta.json())
        f = fila()
        assert f["fecha_certificado"] == hoy.isoformat()
        assert f["en_riesgo"] and f["fecha_disponible_estimada"] == (lote.fecha_entrega + USO).isoformat()
        assert f["fecha_liberacion"] is None and f["estado"] != "liberado"
        svc.avanzar_hasta(lote.fecha_entrega)
        assert fila()["fecha_disponible_estimada"] is None
        tarea = next(t for t in informe(svc)["tareas"] if t["lote"] == lote.id)
        assert tarea["accion"] == "Confirmar recepción"
        llegada = lote.fecha_entrega + timedelta(days=1)
        svc.registrar(Llegada(lote_id=lote.id, fecha=llegada))
        f = fila()
        # Liberado al llegar, pero se usa desde el día siguiente: hasta entonces sigue en riesgo.
        assert f["estado"] == "liberado" and f["en_riesgo"]
        assert f["fecha_liberacion"] == llegada.isoformat()
        assert f["fecha_disponible_estimada"] == (llegada + USO).isoformat()
        assert f["fecha_certificado"] == hoy.isoformat()
        svc.avanzar_hasta(llegada + USO)
        assert not fila()["en_riesgo"]


@pytest.mark.parametrize("primero,dias", [(CertificadoEmitido, 1), (Llegada, 1), (Llegada, 0)])
def test_liberacion_requiere_ambos_hitos(primero, dias):
    svc = servicio_base()
    lote = svc.lote("AC-P2")
    proveedor = svc.proveedores[lote.proveedor_id]
    svc.registrar(primero(lote_id=lote.id, fecha=svc.hoy))
    assert reglas.fecha_liberacion(lote) is None
    if primero is Llegada:
        assert reglas.estado(lote, svc.hoy) == EstadoLote.retenido
    else:
        assert reglas.fecha_disponible(lote, proveedor, svc.hoy) == lote.fecha_entrega + USO
    segundo = Llegada if primero is CertificadoEmitido else CertificadoEmitido
    fecha = svc.hoy + timedelta(days=dias)
    svc.registrar(segundo(lote_id=lote.id, fecha=fecha))
    assert reglas.estado(lote, svc.hoy) == EstadoLote.liberado
    assert reglas.fecha_liberacion(lote) == fecha
    assert reglas.fecha_disponible(lote, proveedor, svc.hoy) == fecha + USO


def test_rechazo_invalida_certificado_y_reposicion_requiere_otro():
    svc = servicio_base()
    lote = svc.lote("AC-P2")
    svc.registrar(CertificadoEmitido(lote_id=lote.id, fecha=svc.hoy))
    svc.registrar(EnsayoRechazado(lote_id=lote.id, fecha=svc.hoy))
    assert reglas.fecha_disponible(lote, svc.proveedores[lote.proveedor_id], svc.hoy) is None
    assert lote.fecha_certificado is None
    svc.registrar(ReposicionConfirmada(lote_id=lote.id, fecha=svc.hoy,
                                      nueva_fecha_entrega=lote.fecha_entrega))
    svc.registrar(Llegada(lote_id=lote.id, fecha=lote.fecha_entrega))
    assert reglas.estado(lote, svc.hoy) == EstadoLote.retenido
    assert reglas.fecha_liberacion(lote) is None


def test_acero_recibido_con_plazo_de_certificacion_vencido():
    from .comparacion import material_fuera_de_plazo

    svc = servicio_base()
    svc.auto_avance = False
    lote = svc.lote("AC-P2")
    prov = svc.proveedores[lote.proveedor_id]
    svc.registrar(Llegada(lote_id=lote.id, fecha=svc.hoy))
    prevista = reglas.fecha_certificado_estimada(lote, prov)
    svc.avanzar_hasta(prevista)
    assert reglas.fecha_disponible(lote, prov, svc.hoy) == prevista + USO
    svc.avanzar_hasta(prevista + timedelta(days=1))
    assert reglas.estado(lote, svc.hoy) == EstadoLote.retenido
    assert reglas.fecha_disponible(lote, prov, svc.hoy) is None
    assert reglas.en_riesgo(lote, prov, svc.hoy)

    partida = lote.partidas[0]
    proyecto = SimpleNamespace(start=datetime.combine(svc.hoy, time.min))
    tramo = SimpleNamespace(start_h=10, fixed=False)
    programa = SimpleNamespace(by_id=lambda: {partida: tramo})

    def vetada(pendiente):
        asignacion = {"ciclos": [{"partida": partida, "pendiente_despacho_kg": pendiente}]}
        with svc.lock:
            filas = material_fuera_de_plazo(svc, proyecto, programa, asignacion)
        return any(f["lote"] == lote.id for f in filas)

    assert vetada(1)
    assert not vetada(0)
    svc.registrar(CertificadoEmitido(lote_id=lote.id, fecha=svc.hoy))
    assert vetada(1)
    tramo.start_h = 24
    assert not vetada(1)
