"""Puente al programa aprobado del motor y sus eventos canónicos."""
from datetime import datetime, time, timedelta
from threading import Lock
from math import ceil
from uuid import uuid4

from . import reglas
from .caso import cargar, servicio_base
from .ciclos import asignar_ciclos, proyecto_con_reservas
from .comparacion import contexto, ficha
from .modelos import TipoMaterial
from .puerto import conectar
from .servicio import ServicioAbastecimiento
from constructiq.domain.models import ActivityStatus, ApprovalStatus, DisruptionEvent, EventType
from constructiq.storage.service import ReplanningService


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
    ciclos = {}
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
                uso = sum(m.quantity for m in modo.materials if m.material_id == 'acero' or m.material_id.startswith('acero:'))
            else:
                uso = (actividad.quantity or 0) if (actividad.unit == 'm3' and
                    (actividad.sector or '').startswith('muros')) else 0
            if uso:
                partidas.append(actividad.id)
                cantidad += uso
                if lote.material == TipoMaterial.acero:
                    ciclos[actividad.id] = dict(lote_id=lote.id, demanda_kg=ceil(uso),
                        fecha_necesaria=(proyecto.start + timedelta(hours=tramo.start_h)).date(),
                        inicio_h=tramo.start_h)
        if not partidas:
            continue
        primera = min(tramos[p].start_h for p in partidas)
        necesidad = (proyecto.start + timedelta(hours=primera)).date()
        lote.partidas = partidas
        lote.fecha_necesaria = necesidad
        lote.fecha_entrega = necesidad - timedelta(days=3 if lote.requiere_certificado else 0)
        lote.cantidad = (f'{ceil(cantidad)} kg' if lote.requiere_certificado else f'{cantidad:.2f} m³')
        if lote.material == TipoMaterial.acero:
            lote.cantidad_kg = ceil(cantidad)
        else:
            lote.hormigon_muros_m3 = round(cantidad, 6)
        lotes.append(lote)
    hoy = (proyecto.start + timedelta(hours=proyecto.status_h)).date()
    servicio = ServicioAbastecimiento(list(base.proveedores.values()), lotes, hoy=hoy)
    servicio.precios_unitarios_uf = base.precios_unitarios_uf
    servicio.ciclos_acero = ciclos
    return servicio


class Integracion:
    def __init__(self, replanificador, abastecimiento, caso=None, registro=None):
        self.motor = replanificador
        self.registro = registro  # Registro del plan de acción (opcional)
        self.fichas = {}
        self.abastecimiento = abastecimiento
        self.caso = caso if caso is not None else cargar()
        if caso is None and replanificador.ws.project.metadata.get('floors'):
            self.caso['demo']['pisos_tipo'] = replanificador.ws.project.metadata['floors']
        self.version = replanificador.ws.project.version
        self.calculo = Lock()
        self.revisiones_propuestas = {}
        conectar(replanificador.ws, abastecimiento)

    def conciliar(self):
        ws, svc = self.motor.ws, self.abastecimiento
        if ws.approved is None or ws.approved.project_version != ws.project.version:
            raise ValueError("Se requiere el programa aprobado vigente")
        if ws.project.version == self.version:
            return
        if self.caso is None:
            raise ValueError("Falta el caso base para conciliar el programa")
        nuevo = desde_programa(ws, self.caso)
        # Mantener novedades, entregas, certificados e inventario registrados.
        for clave, lote in nuevo.lotes.items():
            anterior = svc.lotes.get(clave)
            if anterior:
                anterior.fecha_necesaria = lote.fecha_necesaria
                anterior.partidas = lote.partidas
                anterior.cantidad = lote.cantidad
                anterior.hormigon_muros_m3 = lote.hormigon_muros_m3
                anterior.cantidad_kg = lote.cantidad_kg
            else:
                svc.lotes[clave] = lote
        svc.ciclos_acero = nuevo.ciclos_acero
        svc.hoy = max(svc.hoy, nuevo.hoy)
        self.version = ws.project.version
        for lote in svc.lotes.values():
            svc._evaluar(lote, svc.proveedores[lote.proveedor_id])
        conectar(ws, svc)

    def preparar(self, evidencias, asignacion=None):
        self.conciliar()
        ws = self.motor.ws
        proyecto, programa = ws.project, ws.approved
        svc = self.abastecimiento
        corte = max(proyecto.status_h, _hora(proyecto, svc.hoy))
        tramos = programa.by_id()
        actividades = {a.id: a for a in proyecto.activities}
        cobertura = {e['lote_id']: e for e in svc.inventario.informe(svc)['evaluaciones']}
        ciclos = {f["partida"]: f for f in asignacion["ciclos"]} if asignacion else {}
        eventos, pendientes = [], []
        solicitud = uuid4().hex
        for lote in svc.lotes.values():
            proveedor = svc.proveedores[lote.proveedor_id]
            if not reglas.en_riesgo(lote, proveedor, svc.hoy):
                continue
            refs = evidencias.get(lote.id, [])
            if not refs or not all(r.strip() for r in refs):
                pendientes.append(dict(lote_id=lote.id, motivo='Falta respaldo del imprevisto'))
                continue
            por_ciclo = asignacion is not None and lote.material == TipoMaterial.acero
            cobertura_lote = cobertura.get(lote.id)
            if not por_ciclo and cobertura_lote and cobertura_lote['deficit_kg'] == 0:
                continue
            disponible = reglas.fecha_disponible(lote, proveedor, svc.hoy)
            # Si una partida del lote choca con la disponibilidad, se restringen todas sus partidas
            # pendientes: el motor podría adelantar una que hoy parte después del material.
            candidatas, conflicto = [], False
            for partida in lote.partidas:
                tramo, actividad = tramos.get(partida), actividades.get(partida)
                if tramo is None or actividad is None:
                    pendientes.append(dict(lote_id=lote.id, motivo=f'Partida sin correspondencia: {partida}'))
                    continue
                if actividad.status == ActivityStatus.COMPLETED or tramo.end_h <= corte:
                    continue
                fila = ciclos.get(partida)
                if por_ciclo and fila and fila["pendiente_despacho_kg"] == 0:
                    continue
                if disponible is None:
                    pendientes.append(dict(lote_id=lote.id, motivo=f'Disponibilidad desconocida para {partida}'))
                    continue
                limite = _hora(proyecto, disponible)
                if tramo.start_h < corte and limite > corte:
                    pendientes.append(dict(lote_id=lote.id, motivo=f'Confirmar avance y material de {partida}'))
                    continue
                conflicto |= tramo.start_h < limite
                if (actividad.release_h or 0) < limite:
                    candidatas.append((partida, limite))
            if not conflicto:
                continue
            for partida, limite in candidatas:
                eventos.append(DisruptionEvent(
                    id=f'AB-{solicitud}-{partida}', type=EventType.ACTIVITY_DELAY,
                    effective_h=corte, source='abastecimiento', affected_ids=[partida],
                    magnitude={'activity_id': partida, 'not_before_h': limite},
                    evidence=refs, base_version=proyecto.version,
                    description=f'{lote.id}: disponibilidad estimada {disponible.isoformat()}'))
        return corte, eventos, pendientes

    def _revision(self):
        svc = self.abastecimiento
        return (self.motor.ws.project.version, svc.hoy, len(svc.novedades),
                len(svc.inventario.historial))

    def _acciones(self):
        if self.registro is None:
            return None
        with self.registro.abrir() as plan:
            return list(plan.acciones.values())

    def proponer(self, evidencias, time_budget_s=30, cotizaciones=None):
        with self.calculo:
            svc = self.abastecimiento
            with svc.lock:
                self.conciliar()
                ws = self.motor.ws
                proyecto = ws.project.model_copy(deep=True)
                programa = ws.approved.model_copy(deep=True)
                corte_h = max(proyecto.status_h, _hora(proyecto, svc.hoy))
                asignacion = None
                if getattr(svc, "ciclos_acero", None) and svc.inventario.historial:
                    asignacion = asignar_ciclos(svc, proyecto, programa, corte_h)
                corte, eventos, pendientes = self.preparar(evidencias, asignacion)
                revision = self._revision()
                foto = contexto(svc, proyecto, programa, evidencias, cotizaciones, asignacion,
                                self._acciones())
                if pendientes or not eventos:
                    return dict(estado='requiere_confirmacion' if pendientes else 'sin_cambios',
                                pendientes=pendientes, eventos=eventos, reservas_ciclo=asignacion,
                                contexto=foto)
                if asignacion:
                    proyecto = proyecto_con_reservas(proyecto, asignacion, corte, _hora)
                escenario = ReplanningService(proyecto, self.motor.cfg, llm=self.motor.llm)
                escenario.ws.approved = programa
                # El adaptador de lectura puede consultar el servicio durante el cálculo.
                conectar(escenario.ws, svc)
            propuesta = escenario.submit_events(eventos, cut_h=corte, time_budget_s=time_budget_s)
            with svc.lock, self.motor.lock:
                if self._revision() != revision:
                    propuesta.status = ApprovalStatus.SUPERSEDED
                if propuesta.status == ApprovalStatus.PROPOSED:
                    for anterior in self.motor.proposals.values():
                        if anterior.status == ApprovalStatus.PROPOSED:
                            anterior.status = ApprovalStatus.SUPERSEDED
                            self.motor._save_proposal(anterior)
                self.motor.proposals[propuesta.id] = propuesta
                proyectos = getattr(self.motor, "_proposal_projects", {})
                proyectos.update(getattr(escenario, "_proposal_projects", {}))
                self.motor._proposal_projects = proyectos
                self.motor._save_proposal(propuesta)
                self.revisiones_propuestas[propuesta.id] = revision
                comparacion = ficha(propuesta, foto, proyecto, svc)
                self.fichas[propuesta.id] = dict(proyecto=proyecto, programa=programa,
                                                 evidencias=evidencias, asignacion=asignacion,
                                                 ficha=comparacion)
            return dict(estado=propuesta.status.value, propuesta=propuesta, eventos=eventos,
                        pendientes=[], reservas_ciclo=asignacion, comparacion=comparacion)

    def comparar(self, propuesta_id, cotizaciones=None):
        """Ficha de una propuesta. Las cotizaciones solo recalculan el presupuesto de materiales."""
        with self.abastecimiento.lock:
            guardada = self.fichas.get(propuesta_id)
            if guardada is None:
                raise KeyError(propuesta_id)
            propuesta = self.motor.proposals[propuesta_id]
            if cotizaciones is None:
                return dict(guardada["ficha"], estado_propuesta=propuesta.status.value)
            if self.revisiones_propuestas.get(propuesta_id) != self._revision():
                raise ValueError("Los datos cambiaron desde la propuesta: volver a calcular")
            foto = contexto(self.abastecimiento, guardada["proyecto"], guardada["programa"],
                            guardada["evidencias"], cotizaciones, guardada["asignacion"], self._acciones())
            return ficha(propuesta, foto, guardada["proyecto"], self.abastecimiento)

    def aprobar(self, propuesta_id, alternativa_id, responsable):
        """La aprobación humana requiere que la evidencia y el corte sigan vigentes."""
        with self.abastecimiento.lock:
            revision = self.revisiones_propuestas.get(propuesta_id)
            if revision is None or revision != self._revision():
                raise ValueError("La propuesta venció: actualizar datos y volver a calcular")
            programa = self.motor.approve(propuesta_id, alternativa_id, responsable)
            self.conciliar()
            return programa
