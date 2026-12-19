"""Holgura de suministro: hasta qué fecha puede quedar utilizable un lote sin mover el término.

Usa el impacto pasivo del motor (mantener el orden vigente) sobre el avance congelado al corte.
El impacto se mide contra el pasivo sin cambios con el mismo corte, no contra el programa
aprobado: la reprogramación del motor puede recuperar parte, así que es una cota prudente.
No considera el stock de bodega: describe qué pasa si el lote completo llega en esa fecha.
"""
from datetime import timedelta

from . import reglas
from .comparacion import _hora
from constructiq.domain.models import ActivityStatus
from constructiq.planning.events import freeze_progress
from constructiq.planning.replanning import passive_impact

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

    def _preparar(self):
        clave = self.revision()
        if clave != self._clave:
            proyecto, programa = self.ws.project, self.ws.approved
            corte = max(proyecto.status_h, _hora(proyecto, self.svc.hoy))
            congelado = freeze_progress(proyecto, programa, corte)
            base, _ = passive_impact(congelado.model_copy(deep=True), programa.model_copy(deep=True))
            self._estado = dict(corte=corte, congelado=congelado, programa=programa,
                                base_h=None if base is None else base.makespan_h)
            self._clave, self._cache = clave, {}
        return self._estado

    def _impacto(self, estado, partidas, fecha):
        """Horas que se mueve el término si el material queda utilizable en `fecha`."""
        if estado["base_h"] is None:
            return None
        proyecto = estado["congelado"].model_copy(deep=True)
        limite = _hora(proyecto, fecha)
        for actividad in proyecto.activities:
            if actividad.id in partidas and actividad.status == ActivityStatus.PLANNED:
                actividad.release_h = max(actividad.release_h or 0, limite)
        programa, _ = passive_impact(proyecto, estado["programa"].model_copy(deep=True))
        return None if programa is None else programa.makespan_h - estado["base_h"]

    def _ultimo_dia_igual(self, estado, partidas, inicio, desde, valor):
        """Mayor d en [desde, HORIZONTE] con impacto <= valor (la curva es no decreciente)."""
        bajo, alto = desde, HORIZONTE_DIAS
        if (self._impacto(estado, partidas, inicio + timedelta(days=alto)) or 0) <= valor:
            return alto
        while alto - bajo > 1:
            medio = (bajo + alto) // 2
            if (self._impacto(estado, partidas, inicio + timedelta(days=medio)) or 0) <= valor:
                bajo = medio
            else:
                alto = medio
        return bajo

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
        if (self._impacto(estado, pendientes, inicio) or 0) > 0:
            holgura = -1  # ya en la fecha de necesidad mueve el término
        else:
            holgura = self._ultimo_dia_igual(estado, pendientes, inicio, 0, 0)
        escalones = []
        desde = holgura + 1
        while desde <= HORIZONTE_DIAS and len(escalones) < 2:
            valor = self._impacto(estado, pendientes, inicio + timedelta(days=desde))
            if valor is None:
                break
            escalones.append(dict(desde=inicio + timedelta(days=desde), impacto_h=valor))
            desde = self._ultimo_dia_igual(estado, pendientes, inicio, desde, valor) + 1
        disponible = reglas.fecha_disponible(lote, self.svc.proveedores[lote.proveedor_id], self.svc.hoy)
        actual = None if disponible is None else self._impacto(estado, pendientes, disponible)
        limite = None if holgura < 0 else inicio + timedelta(days=holgura)
        salida = dict(lote=lote_id, holgura_dias=max(holgura, 0), fecha_limite_sin_impacto=limite,
                      disponible=disponible, impacto_actual_h=actual, escalones=escalones,
                      supuesto=SUPUESTO)
        self._cache[lote_id] = salida
        return salida
