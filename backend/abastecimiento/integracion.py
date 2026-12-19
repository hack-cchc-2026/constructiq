"""Puente al programa aprobado del motor y sus eventos canónicos."""
from copy import deepcopy
from datetime import datetime, time, timedelta
from threading import Lock, Thread
from math import ceil
from uuid import uuid4

from . import reglas
from .caso import cargar, servicio_base
from .ciclos import asignar_ciclos, proyecto_con_reservas
from .comparacion import _hora, contexto, ficha, material_fuera_de_plazo
from .modelos import EstadoLote, TipoMaterial
from .puerto import conectar, revision_abastecimiento
from constructiq.agents.harness import RunState
from constructiq.domain.exceptions import StaleProposalError
from .servicio import ServicioAbastecimiento
from constructiq.domain.models import ActivityStatus, ApprovalStatus, DisruptionEvent, EventType
from constructiq.storage.service import ReplanningService


CRITERIOS = {
    "ficha": "Veto con la asignación de bodega de la ficha de abastecimiento de esta propuesta.",
    "corte_vigente": "Veto con el corte de bodega del día: los ciclos de acero cubiertos por stock "
                     "no esperan el despacho.",
    "sin_ciclos_de_acero": "Veto por la disponibilidad de cada lote (no hay ciclos de acero).",
    "prudente_sin_corte_vigente": "Sin corte de bodega verificable del día no se supone stock: todo "
                                  "el acero depende del despacho.",
    "prudente_asignacion_invalida": "Las reservas de bodega no se pueden asignar a ciclos pendientes "
                                    "(p. ej. reserva para una partida ya iniciada): todo el acero "
                                    "depende del despacho.",
}


def razon_veto(fila):
    """Texto verificable de una fila de ``material_fuera_de_plazo``: fechas, lote y cobertura."""
    if fila["disponible"] is None:
        texto = (f"{fila['partida']} parte el {fila['inicio']} y {fila['lote']} no tiene fecha de "
                 "disponibilidad verificable")
    else:
        texto = (f"{fila['partida']} parte el {fila['inicio']} y {fila['lote']} queda disponible el "
                 f"{fila['disponible']} (faltan {fila['faltan_h']} h)")
    if fila.get("pendiente_despacho_kg"):
        texto += (f"; bodega cubre {fila['bodega_kg']} kg y {fila['pendiente_despacho_kg']} kg "
                  "dependen del despacho")
    return texto


def mensaje_veto(filas, maximo=3):
    resto = len(filas) - maximo
    return ("Veto de abastecimiento: " + "; ".join(f["motivo"] for f in filas[:maximo])
            + (f" (y {resto} partida(s) más)" if resto > 0 else ""))


def restricciones_suministro(svc, proyecto, programa, corte, asignacion=None):
    """Inicio mínimo de cada partida pendiente según la disponibilidad de su lote.

    Se aplica a todos los lotes no liberados para que el motor no adelante una partida antes de
    que llegue su material. Los ciclos de acero con reserva usan el balance de inventario.
    """
    tramos = programa.by_id()
    actividades = {a.id: a for a in proyecto.activities}
    ciclos = {f["partida"] for f in asignacion["ciclos"]} if asignacion else set()
    limites = {}
    for lote in svc.lotes.values():
        if reglas.utilizable(lote, svc.proveedores[lote.proveedor_id], svc.hoy):
            continue
        disponible = reglas.fecha_disponible(lote, svc.proveedores[lote.proveedor_id], svc.hoy)
        if disponible is None:
            continue  # sin fecha: preparar() lo deja pendiente y el veto lo bloquea
        limite = _hora(proyecto, disponible)
        for partida in lote.partidas:
            actividad, tramo = actividades.get(partida), tramos.get(partida)
            if (partida in ciclos or actividad is None or tramo is None
                    or actividad.status != ActivityStatus.PLANNED or tramo.start_h < corte):
                continue
            if limite > corte and (actividad.release_h or 0) < limite:
                limites[partida] = dict(lote=lote.id, not_before_h=limite, disponible=disponible)
    return limites


def desde_programa(workspace, caso):
    """Inicializa lotes agregados con la demanda y los hitos del programa vigente."""
    proyecto, programa = workspace.project, workspace.approved
    if programa is None or programa.project_version != proyecto.version:
        raise ValueError("Se requiere el programa aprobado vigente")
    base = servicio_base(inicio=proyecto.start.date(), caso=caso, losas=True)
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
                # HO: muros; HL: losas (el motor suma las vigas al hormigón de losa).
                sector = 'losas' if lote.hormigon_losas_m3 is not None else 'muros'
                uso = (actividad.quantity or 0) if (actividad.unit == 'm3' and
                    (actividad.sector or '').startswith(sector)) else 0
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
        elif lote.hormigon_losas_m3 is not None:
            lote.hormigon_losas_m3 = round(cantidad, 6)
        else:
            lote.hormigon_muros_m3 = round(cantidad, 6)
        lotes.append(lote)
    hoy = (proyecto.start + timedelta(hours=proyecto.status_h)).date()
    servicio = ServicioAbastecimiento(list(base.proveedores.values()), lotes, hoy=hoy)
    servicio.cantidades_por_piso_tipo = base.cantidades_por_piso_tipo
    servicio.precios_unitarios_uf = base.precios_unitarios_uf
    servicio.ciclos_acero = ciclos
    return servicio


def _restricciones(constraints):
    """Condiciones del jefe de obra tal como el orquestador las entendió, y lo no interpretado."""
    if constraints is None:
        return {}
    return dict(restricciones_jefe=constraints.describe(), no_interpretado=list(constraints.unparsed))


class Integracion:
    def __init__(self, replanificador, abastecimiento, caso=None, registro=None,
                 reevaluar=False, sincrono=False):
        self.motor = replanificador
        self.registro = registro  # Registro del plan de acción (opcional)
        self.fichas = {}
        self.abastecimiento = abastecimiento
        self.caso = caso if caso is not None else cargar()
        if caso is None and replanificador.ws.project.metadata.get('floors'):
            self.caso['demo']['pisos_tipo'] = replanificador.ws.project.metadata['floors']
        self.version = replanificador.ws.project.version
        self.calculo = Lock()
        self._solicitud = 0
        self.revisiones_propuestas = {}
        conectar(replanificador.ws, abastecimiento)
        from .sensibilidad import Sensibilidad
        self.sensibilidad = Sensibilidad(replanificador.ws, abastecimiento, self._revision)
        abastecimiento.sensibilidad = self.sensibilidad.lote
        abastecimiento.despacho_minimo = self.sensibilidad.despacho_minimo
        abastecimiento.evidencias_vigentes = lambda: dict((self.vigilada or {}).get('evidencias') or {})
        # Reevaluación: la propuesta vigente y los lotes cuyo dato puede cambiarla.
        self.reevaluar, self.sincrono = reevaluar, sincrono
        self.vigilada = None
        self.reevaluacion = None
        abastecimiento.al_registrar.append(self._al_registrar)
        if reevaluar:
            abastecimiento.al_corte_inventario.append(self._al_corte)
        replanificador.register_approval_guard(lambda: abastecimiento.lock, self._validar_suministro)

    def _criterio(self, propuesta):
        """(proyecto, asignación de bodega, criterio) con que se evalúa el veto. Con svc.lock tomado.

        - ``ficha``: la propuesta salió de ``proponer``; se usa lo mismo que vio la ficha.
        - ``corte_vigente``: propuesta directa al motor (grúa, clima) sin ficha; la asignación de
          bodega se calcula con el corte del día para no vetar ciclos de acero que salen del stock.
        - ``prudente_*``: sin corte verificable o con reservas que no se pueden asignar no se supone
          stock: se veta todo lo que dependa del despacho.
        """
        svc = self.abastecimiento
        datos = self.fichas.get(propuesta.id)
        if datos is not None:
            return datos["proyecto"], datos["asignacion"], "ficha"
        proyecto = self.motor.ws.project
        if not getattr(svc, "ciclos_acero", None):
            return proyecto, None, "sin_ciclos_de_acero"
        if svc.inventario.informe(svc)["faltantes"]:
            return proyecto, None, "prudente_sin_corte_vigente"
        corte_h = max(proyecto.status_h, _hora(proyecto, svc.hoy))
        try:
            return proyecto, asignar_ciclos(svc, proyecto, self.motor.ws.approved, corte_h), "corte_vigente"
        except ValueError:
            return proyecto, None, "prudente_asignacion_invalida"

    def _fuera_de_plazo(self, propuesta, alternativa, base=None):
        """Partidas de la alternativa que parten antes de su material. Llamar con svc.lock tomado.

        Cada fila trae ``motivo`` (texto verificable) y, si es un ciclo de acero con asignación,
        cuánto cubre bodega y cuánto depende del despacho."""
        proyecto, asignacion, _ = base or self._criterio(propuesta)
        ciclos = {f["partida"]: f for f in (asignacion or {}).get("ciclos", [])}
        filas = material_fuera_de_plazo(self.abastecimiento, proyecto, alternativa.schedule, asignacion)
        for f in filas:
            ciclo = ciclos.get(f["partida"])
            if ciclo is not None:
                f["bodega_kg"], f["pendiente_despacho_kg"] = ciclo["cubierto_kg"], ciclo["pendiente_despacho_kg"]
            f["motivo"] = razon_veto(f)
        return filas

    def veto_logistico(self, propuesta):
        """Fuente única del veto logístico: la usan el chat, el guardián del motor y ``aprobar``.

        Devuelve ``criterio`` (ver ``_criterio``), ``detalle`` y ``alternativas``: id de alternativa
        -> filas de ``_fuera_de_plazo`` (solo las vetadas). Toma svc.lock (reentrante); no toma el
        candado del motor, así que se puede llamar con o sin él según el orden svc -> motor.
        """
        with self.abastecimiento.lock:
            base = self._criterio(propuesta)
            vetadas = {}
            for alternativa in propuesta.alternatives:
                filas = self._fuera_de_plazo(propuesta, alternativa, base)
                if filas:
                    vetadas[alternativa.id] = filas
            return dict(criterio=base[2], detalle=CRITERIOS[base[2]], alternativas=vetadas)

    @property
    def guardia_activa(self):
        """El motor revalida el veto al aprobar con este puente (otro guardián lo reemplazaría)."""
        return self.motor.approval_guard == self._validar_suministro

    def _validar_suministro(self, propuesta, alternativa):
        """Guardián del motor: también cubre propuestas de clima o grúa enviadas directo al motor."""
        fuera = self._fuera_de_plazo(propuesta, alternativa)
        if fuera:
            raise StaleProposalError(mensaje_veto(fuera))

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
                anterior.hormigon_losas_m3 = lote.hormigon_losas_m3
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
        inventario = svc.inventario.informe(svc)
        cobertura = {e['lote_id']: e for e in inventario['evaluaciones']}
        ciclos = {f["partida"]: f for f in asignacion["ciclos"]} if asignacion else {}
        eventos, pendientes = [], []
        solicitud = uuid4().hex
        for lote in svc.lotes.values():
            proveedor = svc.proveedores[lote.proveedor_id]
            if not reglas.en_riesgo(lote, proveedor, svc.hoy):
                continue
            refs = evidencias.get(lote.id, [])
            liberado = reglas.estado(lote, svc.hoy) == EstadoLote.liberado
            if liberado and not refs:
                # Liberado pero aún no utilizable (acero certificado hoy se usa mañana): el respaldo es
                # el propio certificado registrado, no un imprevisto que el jefe deba documentar.
                refs = [f'{lote.id}: certificado {lote.fecha_certificado.isoformat()}']
            if not refs or not all(r.strip() for r in refs):
                pendientes.append(dict(lote_id=lote.id, motivo='Falta respaldo del imprevisto'))
                continue
            if lote.material == TipoMaterial.acero and inventario['faltantes']:
                # Sin corte vigente no se sabe cuánto acero hay en bodega: no se supone cero.
                pendientes.append(dict(lote_id=lote.id, dato='inventario', motivo=(
                    'Inventario desconocido: ' + '; '.join(inventario['faltantes'])
                    + '. Bodega debe registrar el corte del día (0 kg si no hay stock) con su referencia')))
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
                    if liberado:
                        # Supuesto: la partida ya en curso sigue con el lote liberado; el día de espera
                        # tras el certificado solo restringe partidas que aún no parten.
                        continue
                    pendientes.append(dict(lote_id=lote.id, motivo=f'Confirmar avance y material de {partida}'))
                    continue
                conflicto |= tramo.start_h < limite
                if (actividad.release_h or 0) < limite:
                    candidatas.append((partida, limite))
            if not conflicto:
                continue
            for partida, limite in candidatas:
                eventos.append(DisruptionEvent(
                    # El lote va en el id y en la magnitud: dos lotes pueden restringir la misma
                    # partida (el motor aplica el máximo). supply_lot_id no se valida contra
                    # project.lots, que está vacío en el modo integrado.
                    id=f'AB-{solicitud}-{lote.id}-{partida}', type=EventType.ACTIVITY_DELAY,
                    effective_h=corte, source='abastecimiento', affected_ids=[partida],
                    magnitude={'activity_id': partida, 'not_before_h': limite, 'supply_lot_id': lote.id},
                    evidence=refs, base_version=proyecto.version,
                    description=f'{lote.id}: disponibilidad estimada {disponible.isoformat()}'))
        return corte, eventos, pendientes

    def _revision(self):
        return (self.motor.ws.project.version, *revision_abastecimiento(self.abastecimiento))

    def _acciones(self):
        if self.registro is None:
            return None
        with self.registro.abrir() as plan:
            return list(plan.acciones.values())

    def _vigilar(self, propuesta, comparacion, evidencias, cotizaciones, time_budget_s=30, constraints=None):
        """Lotes cuyo próximo dato puede cambiar la decisión de la propuesta vigente."""
        esperados = {l["lote"]: "novedad" for l in comparacion["lotes"]}
        for l in comparacion["lotes"]:
            if l["disponible_certificado"] is None:
                esperados[l["lote"]] = "reposicion_confirmada"
        for a in comparacion["acciones"]:
            if a["accion"] == "Confirmar recepción":
                esperados[a["lote"]] = "llegada"
        self.vigilada = dict(solicitud=self._solicitud, propuesta_id=propuesta.id,
                             evidencias=deepcopy(evidencias), cotizaciones=deepcopy(cotizaciones),
                             esperados=esperados, recomendada=self._recomendada(comparacion),
                             time_budget_s=time_budget_s, constraints=constraints)

    @staticmethod
    def _recomendada(comparacion):
        rec = next((a for a in comparacion["alternativas"] if a["recomendada"]), None)
        return None if rec is None else dict(id=rec["id"], nombre=rec["nombre"],
                                             termino_h=rec["programa"]["termino_h"])

    def _al_registrar(self, novedad):
        v = self.vigilada
        if v is None or novedad.lote_id not in v["esperados"]:
            return
        tipo = novedad.tipo.replace("_", " ")
        self._programar_reevaluacion(v, f"{tipo} de {novedad.lote_id} ({novedad.fecha})",
                                      v["esperados"][novedad.lote_id])

    def _al_corte(self, corte):
        v = self.vigilada
        if not v or "inventario" not in v["esperados"].values():
            return
        svc = self.abastecimiento
        if not svc.inventario.informe(svc)["faltantes"]:
            self._programar_reevaluacion(v, f"corte de inventario del {corte.fecha}", "inventario")

    def _programar_reevaluacion(self, v, dato, esperado):
        with self.abastecimiento.lock:
            if self.vigilada is not v or v["solicitud"] != self._solicitud:
                return
            self.vigilada = None
            info = dict(propuesta_anterior=v["propuesta_id"], estado="pendiente",
                        dato_recibido=dato, esperado=esperado, resultado=None)
            self.reevaluacion = info
        if not self.reevaluar:
            return
        if self.sincrono:
            self._reevaluar(v, info)
        else:
            Thread(target=self._reevaluar, args=(v, info), daemon=True).start()

    def _reevaluar(self, vigilada, info):
        with self.abastecimiento.lock:
            if vigilada["solicitud"] != self._solicitud:
                info.update(estado=ApprovalStatus.SUPERSEDED.value, resultado=None)
                return
            info["estado"] = "en_curso"
        try:
            r = self.proponer(vigilada["evidencias"], time_budget_s=vigilada["time_budget_s"],
                              cotizaciones=vigilada["cotizaciones"], motivo=info,
                              constraints=vigilada.get("constraints"), _anterior=vigilada)
            estado = r["estado"]
            if "propuesta" in r:
                nueva = self._recomendada(r["comparacion"])
                antes = vigilada["recomendada"]
                cambio = antes is not None and any(antes.get(k) != (nueva or {}).get(k)
                                                   for k in ("nombre", "termino_h"))
                resultado = dict(propuesta_nueva=r["propuesta"].id, recomendada_antes=antes,
                                 recomendada_ahora=nueva, cambio_recomendacion=cambio)
            else:
                resultado = dict(pendientes=r["pendientes"])
        except Exception as error:
            estado, resultado = "error", str(error)[:300]
        with self.abastecimiento.lock:
            if vigilada["solicitud"] != self._solicitud:
                estado, resultado = ApprovalStatus.SUPERSEDED.value, None
            info.update(estado=estado, resultado=resultado)

    def _verificar_solicitud(self, solicitud):
        if solicitud != self._solicitud:
            raise ValueError("Otra solicitud más reciente reemplazó este cálculo")

    def proponer(self, evidencias, time_budget_s=30, cotizaciones=None, motivo=None, *, constraints=None,
                 _anterior=None, cfg=None, reemplazar=True):
        """`constraints` (FeedbackConstraints): condiciones del jefe de obra («Ajustar»). Van al
        orquestador, que deja no aprobables las alternativas que no las cumplen; se conservan en la
        reevaluación automática."""
        # cfg: configuración del motor para este cálculo (None = la del motor). reemplazar=False
        # registra la propuesta sin dejar SUPERSEDED a las vigentes (análisis ampliado pedido por el
        # jefe de obra: ambas quedan aprobables y aprobar una deja vencida a la otra por versión).
        svc = self.abastecimiento
        # Tomar turno antes de esperar el motor. Una reevaluación conserva el turno original.
        with svc.lock:
            if _anterior is None:
                self._solicitud += 1
                self.vigilada = None
                solicitud = self._solicitud
            else:
                solicitud = _anterior["solicitud"]
        with self.calculo:
            with svc.lock:
                self._verificar_solicitud(solicitud)
                self.conciliar()
                ws = self.motor.ws
                proyecto = ws.project.model_copy(deep=True)
                programa = ws.approved.model_copy(deep=True)
                corte_h = max(proyecto.status_h, _hora(proyecto, svc.hoy))
                asignacion = None
                if getattr(svc, "ciclos_acero", None) and not svc.inventario.informe(svc)["faltantes"]:
                    asignacion = asignar_ciclos(svc, proyecto, programa, corte_h)
                corte, eventos, pendientes = self.preparar(evidencias, asignacion)
                revision = self._revision()
                foto = contexto(svc, proyecto, programa, evidencias, cotizaciones, asignacion,
                                self._acciones())
                if motivo:
                    foto["reevaluacion"] = dict(motivo)
                if pendientes or not eventos:
                    self.vigilada = None
                    if self.reevaluar and pendientes and (_anterior or any(
                            p.get("dato") == "inventario" for p in pendientes)):
                        anterior = _anterior or {}
                        esperados = {k: v for k, v in anterior.get("esperados", {}).items()
                                     if v != "inventario"}
                        esperados.update({p["lote_id"]: "novedad" for p in pendientes})
                        esperados.update({p["lote_id"]: "inventario" for p in pendientes
                                          if p.get("dato") == "inventario"})
                        self.vigilada = dict(solicitud=solicitud, propuesta_id=anterior.get("propuesta_id"),
                                             recomendada=anterior.get("recomendada"), esperados=esperados,
                                             evidencias=deepcopy(evidencias), cotizaciones=deepcopy(cotizaciones),
                                             time_budget_s=time_budget_s, constraints=constraints)
                    return dict(estado='requiere_confirmacion' if pendientes else 'sin_cambios',
                                pendientes=pendientes, eventos=eventos, reservas_ciclo=asignacion,
                                contexto=foto, **_restricciones(constraints))
                if asignacion:
                    proyecto = proyecto_con_reservas(proyecto, asignacion, corte, _hora)
                suministro = restricciones_suministro(svc, proyecto, programa, corte, asignacion)
                for actividad in proyecto.activities:
                    if actividad.id in suministro:
                        actividad.release_h = max(actividad.release_h or 0,
                                                  suministro[actividad.id]["not_before_h"])
                escenario = ReplanningService(proyecto, cfg or self.motor.cfg, llm=self.motor.llm)
                escenario.ws.approved = programa
                # El adaptador de lectura puede consultar el servicio durante el cálculo.
                conectar(escenario.ws, svc)
            propuesta = escenario.submit_events(eventos, cut_h=corte, time_budget_s=time_budget_s,
                                               constraints=constraints)
            # Orden de candados: svc -> motor, el mismo de ReplanningService.approve con el guardián.
            # svc.lock se mantiene hasta registrar, así ninguna aprobación se cuela entre medio.
            with svc.lock:
                self._verificar_solicitud(solicitud)
                with self.motor.lock:
                    if self._revision() != revision:
                        propuesta.status = ApprovalStatus.SUPERSEDED
                        self.motor._mark(propuesta, RunState.SUPERSEDED, "revision_cambio_durante_calculo")
                self.motor.register_external_proposal(propuesta, escenario.proposal_projects(propuesta.id),
                                                      supersede_previous=reemplazar, constraints=constraints)
                self.revisiones_propuestas[propuesta.id] = revision
                comparacion = ficha(propuesta, foto, proyecto, svc, asignacion)
                if motivo:
                    comparacion["reevaluacion"] = dict(propuesta_anterior=motivo["propuesta_anterior"],
                                                       dato_recibido=motivo["dato_recibido"])
                self.fichas[propuesta.id] = dict(proyecto=proyecto, programa=programa,
                                                 evidencias=evidencias, asignacion=asignacion,
                                                 ficha=comparacion)
                if propuesta.status == ApprovalStatus.PROPOSED:
                    self._vigilar(propuesta, comparacion, evidencias, cotizaciones, time_budget_s, constraints)
            return dict(estado=propuesta.status.value, propuesta=propuesta, eventos=eventos,
                        pendientes=[], reservas_ciclo=asignacion, comparacion=comparacion,
                        restricciones_suministro=suministro, **_restricciones(constraints))

    def comparar(self, propuesta_id, cotizaciones=None):
        """Ficha de una propuesta. Las cotizaciones solo recalculan el presupuesto de materiales."""
        with self.abastecimiento.lock:
            guardada = self.fichas.get(propuesta_id)
            if guardada is None:
                raise KeyError(propuesta_id)
            propuesta = self.motor.proposals[propuesta_id]
            vigente = (propuesta.status == ApprovalStatus.PROPOSED
                       and self.revisiones_propuestas.get(propuesta_id) == self._revision())
            if cotizaciones is None:
                salida = dict(guardada["ficha"], estado_propuesta=propuesta.status.value, vigente=vigente)
                if not vigente:
                    # Conservar la ficha original para auditoría, sin publicar montos caducados.
                    salida["alternativas"] = deepcopy(salida["alternativas"])
                    for alternativa in salida["alternativas"]:
                        alternativa["presupuesto"].pop("estimacion_gg", None)
                    decision = dict(salida["decision"], definitiva=False)
                    decision["motivos_provisional"] = [*decision["motivos_provisional"],
                        f"Propuesta no vigente ({propuesta.status.value} o datos actualizados)"]
                    salida["decision"] = decision
                    salida["mensaje"] = "Propuesta no vigente. Vuelve a calcular antes de decidir."
                return salida
            if not vigente:
                raise ValueError("Los datos cambiaron desde la propuesta: volver a calcular")
            foto = contexto(self.abastecimiento, guardada["proyecto"], guardada["programa"],
                            guardada["evidencias"], cotizaciones, guardada["asignacion"], self._acciones())
            return ficha(propuesta, foto, guardada["proyecto"], self.abastecimiento, guardada["asignacion"])

    def estimacion_vigente(self, propuesta_id, alternativa_id):
        """Proyección compartida por chat y gerencia. Nunca se guarda en el historial de mensajes."""
        from .ahorro import resumen_ahorro

        with self.abastecimiento.lock:
            if not alternativa_id or propuesta_id not in self.fichas:
                return None
            actual = self.comparar(propuesta_id)
            propuesta = self.motor.proposals[propuesta_id]
            if not actual["vigente"] or propuesta.recommended_id != alternativa_id:
                return None
            opcion = next((a for a in actual["alternativas"] if a["id"] == alternativa_id
                           and a["recomendada"] and a["ejecucion"] == "ejecutable"), None)
            calculo = opcion and opcion["presupuesto"].get("estimacion_gg")
            if not calculo or alternativa_id in self.veto_logistico(propuesta)["alternativas"]:
                return None
            decision = actual["decision"]
            nota = resumen_ahorro(calculo)
            if not decision["definitiva"]:
                nota += " Estimación provisional. " + " ".join(decision["motivos_provisional"])
            return dict(calculo, alternativa_id=alternativa_id, provisional=not decision["definitiva"],
                        motivos_provisional=decision["motivos_provisional"], resumen=nota)

    def aprobar(self, propuesta_id, alternativa_id, responsable):
        """La aprobación humana requiere que la evidencia y el corte sigan vigentes."""
        with self.abastecimiento.lock:
            revision = self.revisiones_propuestas.get(propuesta_id)
            if revision is None or revision != self._revision():
                raise ValueError("La propuesta venció: actualizar datos y volver a calcular")
            guardada = self.fichas.get(propuesta_id)
            alternativa = next((a for a in self.motor.proposals[propuesta_id].alternatives
                                if a.id == alternativa_id), None)
            if guardada is None or alternativa is None:
                raise ValueError("Propuesta o alternativa sin revisión de abastecimiento")
            fuera = self._fuera_de_plazo(self.motor.proposals[propuesta_id], alternativa)
            if fuera:
                raise ValueError(mensaje_veto(fuera))
            # El motor vuelve a pasar por _validar_suministro (mismo criterio) antes de aplicar.
            programa = self.motor.approve(propuesta_id, alternativa_id, responsable)
            self.vigilada = None
            self.conciliar()
            return programa
