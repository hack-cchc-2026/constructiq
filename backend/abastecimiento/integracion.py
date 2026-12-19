"""Puente al programa aprobado del motor y sus eventos canónicos."""
from datetime import datetime, time, timedelta
from math import ceil
from uuid import uuid4

from . import reglas
from .caso import servicio_base
from .modelos import TipoMaterial
from .puerto import conectar
from .servicio import ServicioAbastecimiento
from constructiq.domain.models import ActivityStatus, DisruptionEvent, EventType


def _hora(proyecto, fecha):
    inicio = datetime.combine(fecha, time.min, tzinfo=proyecto.start.tzinfo)
    return max(0, ceil((inicio - proyecto.start).total_seconds() / 3600))


def desde_programa(workspace, caso):
    """Inicializa lotes agregados con la demanda y los hitos del programa vigente."""
    proyecto, programa = workspace.project, workspace.approved
    if programa is None or programa.project_version != proyecto.version:
        raise ValueError("Se requiere el programa aprobado vigente")
    base = servicio_base(inicio=proyecto.start.date(), caso=caso)
    tramos = programa.by_id()
    lotes = []
    for lote in base.lotes.values():
        piso = int(lote.id.split('P')[-1])
        partidas = []
        cantidad = 0
        for actividad in proyecto.activities:
            if actividad.floor != piso or actividad.id not in tramos:
                continue
            tramo = tramos[actividad.id]
            modo = next(m for m in actividad.modes if m.id == tramo.mode_id)
            if lote.material == TipoMaterial.acero:
                uso = sum(m.quantity for m in modo.materials if m.material_id == 'acero')
            else:
                uso = (actividad.quantity or 0) if (actividad.unit == 'm3' and
                    (actividad.sector or '').startswith('muros')) else 0
            if uso:
                partidas.append(actividad.id)
                cantidad += uso
        if not partidas:
            continue
        primera = min(tramos[p].start_h for p in partidas)
        necesidad = (proyecto.start + timedelta(hours=primera)).date()
        lote.partidas = partidas
        lote.fecha_necesaria = necesidad
        lote.fecha_entrega = necesidad - timedelta(days=3 if lote.requiere_certificado else 0)
        lote.cantidad = (f'{ceil(cantidad)} kg' if lote.requiere_certificado else f'{cantidad:.2f} m³')
        lotes.append(lote)
    hoy = (proyecto.start + timedelta(hours=proyecto.status_h)).date()
    return ServicioAbastecimiento(list(base.proveedores.values()), lotes, hoy=hoy)


class Integracion:
    def __init__(self, replanificador, abastecimiento):
        self.motor = replanificador
        self.abastecimiento = abastecimiento
        self.sesion = uuid4().hex
        self.version = replanificador.ws.project.version
        conectar(replanificador.ws, abastecimiento)

    def preparar(self, evidencias):
        ws = self.motor.ws
        proyecto, programa = ws.project, ws.approved
        if programa is None or proyecto.version != self.version:
            raise ValueError('El programa aprobado cambió. Se debe conciliar el abastecimiento vigente')
        svc = self.abastecimiento
        corte = max(proyecto.status_h, _hora(proyecto, svc.hoy))
        tramos = programa.by_id()
        actividades = {a.id: a for a in proyecto.activities}
        cobertura = {e['lote_id']: e for e in svc.inventario.informe(svc)['evaluaciones']}
        eventos, pendientes = [], []
        for lote in svc.lotes.values():
            proveedor = svc.proveedores[lote.proveedor_id]
            if not reglas.en_riesgo(lote, proveedor, svc.hoy):
                continue
            refs = evidencias.get(lote.id, [])
            if not refs or not all(r.strip() for r in refs):
                pendientes.append(dict(lote_id=lote.id, motivo='Falta respaldo del imprevisto'))
                continue
            cobertura_lote = cobertura.get(lote.id)
            if cobertura_lote and cobertura_lote['deficit_kg'] == 0:
                continue
            disponible = reglas.fecha_disponible(lote, proveedor, svc.hoy)
            if disponible is None:
                pendientes.append(dict(lote_id=lote.id, motivo='Disponibilidad desconocida'))
                continue
            limite = _hora(proyecto, disponible)
            for partida in lote.partidas:
                tramo, actividad = tramos.get(partida), actividades.get(partida)
                if tramo is None or actividad is None:
                    pendientes.append(dict(lote_id=lote.id, motivo=f'Partida sin correspondencia: {partida}'))
                    continue
                if actividad.status == ActivityStatus.COMPLETED or tramo.end_h <= corte:
                    continue
                if tramo.start_h < corte and limite > corte:
                    pendientes.append(dict(lote_id=lote.id, motivo=f'Confirmar avance y material de {partida}'))
                    continue
                if tramo.start_h >= limite:
                    continue
                eventos.append(DisruptionEvent(
                    id=f'AB-{self.sesion}-{proyecto.version}-{lote.id}-{partida}-{limite}',
                    type=EventType.ACTIVITY_DELAY, effective_h=corte, source='abastecimiento',
                    affected_ids=[partida], magnitude={'activity_id': partida, 'not_before_h': limite},
                    evidence=refs, base_version=proyecto.version,
                    description=f'{lote.id}: disponibilidad estimada {disponible.isoformat()}'))
        return corte, eventos, pendientes

    def proponer(self, evidencias, time_budget_s=30):
        with self.abastecimiento.lock:
            corte, eventos, pendientes = self.preparar(evidencias)
            if pendientes or not eventos:
                return dict(estado='requiere_confirmacion' if pendientes else 'sin_cambios',
                            pendientes=pendientes, eventos=eventos)
            conectar(self.motor.ws, self.abastecimiento)
            propuesta = self.motor.submit_events(eventos, cut_h=corte, time_budget_s=time_budget_s)
            return dict(estado=propuesta.status.value, propuesta=propuesta, eventos=eventos, pendientes=[])
