"""Holgura de suministro: hasta qué fecha puede quedar utilizable un lote sin mover el término.

Usa el impacto pasivo del motor (desplazamiento a la derecha) sobre el avance congelado al corte,
tomado como maximo acumulado por dia (curva no decreciente).
El impacto se mide contra el pasivo sin cambios con el mismo corte, no contra el programa
aprobado: la reprogramación del motor puede recuperar parte, así que es una cota prudente.
No considera el stock de bodega: describe qué pasa si el lote completo llega en esa fecha.
"""
from datetime import timedelta
from threading import RLock

from . import reglas
from .comparacion import _hora
from constructiq.domain.models import ActivityStatus
from constructiq.planning.events import freeze_progress
from constructiq.planning.replanning import passive_makespan

HORIZONTE_DIAS = 45
SUPUESTO = ("Sin reorganizar el programa ni usar stock de bodega; el motor puede recuperar parte. "
            "Material utilizable desde las 00:00 del día indicado.")


class Sensibilidad:
    """Curvas por lote con caché por versión del programa y estado de abastecimiento."""

    def __init__(self, workspace, servicio, revision):
        self.ws = workspace
        self.svc = servicio
        self.revision = revision  # callable: cambia cuando cambia programa, reloj, novedades o bodega
        self._clave = None
        self._cache = {}
        self._candado = RLock()

    def _preparar(self):
        clave = self.revision()
        if clave != self._clave:
            proyecto, programa = self.ws.project, self.ws.approved
            corte = max(proyecto.status_h, _hora(proyecto, self.svc.hoy))
            congelado = freeze_progress(proyecto, programa, corte)
            base_h = passive_makespan(congelado.model_copy(deep=True), programa)
            self._estado = dict(corte=corte, congelado=congelado, programa=programa, base_h=base_h)
            self._clave, self._cache = clave, {}
        return self._estado

    def _impacto(self, estado, partidas, fecha):
        """Horas que se mueve el término si el material queda utilizable en `fecha`."""
        if estado["base_h"] is None:
            return None
        # Una sola copia de trabajo por estado: se cambian las liberaciones y se restauran.
        with self._candado:
            proyecto = estado.get("trabajo")
            if proyecto is None:
                proyecto = estado["trabajo"] = estado["congelado"].model_copy(deep=True)
            limite = _hora(proyecto, fecha)
            previas = {}
            for actividad in proyecto.activities:
                if actividad.id in partidas and actividad.status == ActivityStatus.PLANNED:
                    previas[actividad.id] = actividad.release_h
                    actividad.release_h = max(actividad.release_h or 0, limite)
            try:
                termino = passive_makespan(proyecto, estado["programa"])
            finally:
                for actividad in proyecto.activities:
                    if actividad.id in previas:
                        actividad.release_h = previas[actividad.id]
        return None if termino is None else termino - estado["base_h"]

    def _curva(self, estado, partidas, inicio):
        """Impacto por dia de atraso como maximo acumulado: cota prudente y no decreciente.

        El pasivo del motor es una heuristica (desplazamiento a la derecha): un dia mas de atraso
        puede dar un termino algo menor que el anterior. Para la holgura se usa el peor impacto
        visto hasta ese dia. Se evalua dia a dia y solo hasta donde se necesita.
        """
        env = []

        def valor(d):
            while len(env) <= d:
                v = self._impacto(estado, partidas, inicio + timedelta(days=len(env)))
                if v is None:
                    return None
                env.append(max(v, env[-1]) if env else v)
            return env[d]
        return valor

    def lote(self, lote_id):
        """Holgura, fecha límite, impacto con la disponibilidad actual y el escalón siguiente."""
        estado = self._preparar()
        if lote_id in self._cache:
            return self._cache[lote_id]
        lote = self.svc.lote(lote_id)
        pendientes = {a.id for a in estado["congelado"].activities
                      if a.id in lote.partidas and a.status == ActivityStatus.PLANNED}
        if not pendientes or estado["base_h"] is None:
            self._cache[lote_id] = None
            return None
        inicio = lote.fecha_necesaria
        curva = self._curva(estado, pendientes, inicio)
        holgura = -1  # -1: ya en la fecha de necesidad mueve el término
        while holgura < HORIZONTE_DIAS and (curva(holgura + 1) or 0) == 0:
            holgura += 1
        escalones = []
        desde = holgura + 1
        while desde <= HORIZONTE_DIAS and len(escalones) < 2:
            valor = curva(desde)
            if valor is None:
                break
            escalones.append(dict(desde=inicio + timedelta(days=desde), impacto_h=valor))
            while desde <= HORIZONTE_DIAS and curva(desde) == valor:
                desde += 1
        disponible = reglas.fecha_disponible(lote, self.svc.proveedores[lote.proveedor_id], self.svc.hoy)
        if disponible is None:
            actual = None
        elif 0 <= (disponible - inicio).days <= HORIZONTE_DIAS:
            actual = curva((disponible - inicio).days)
        else:
            actual = self._impacto(estado, pendientes, disponible)
        limite = None if holgura < 0 else inicio + timedelta(days=holgura)
        salida = dict(lote=lote_id, holgura_dias=max(holgura, 0), fecha_limite_sin_impacto=limite,
                      disponible=disponible, impacto_actual_h=actual, escalones=escalones,
                      supuesto=SUPUESTO)
        self._cache[lote_id] = salida
        return salida
