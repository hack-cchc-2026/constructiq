"""Servicio de abastecimiento: guarda los lotes, aplica novedades y emite eventos.

Uso:
    svc = ServicioAbastecimiento(proveedores, lotes)
    eventos = svc.registrar(AtrasoDespacho(lote_id="AC-P3", fecha=..., dias=4))
    eventos = svc.avanzar_hasta(date(2027, 1, 20))
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from . import reglas
from .inventario import Inventario
from threading import RLock
from .modelos import (
    AtrasoDespacho, CertificadoEmitido, DemoraCertificado, EnsayoRechazado,
    EstadoAlerta, EventoAbastecimiento, Llegada, Lote, Motivo, Novedad,
    Proveedor, ReposicionConfirmada, Severidad,
)


class LoteNoEncontrado(KeyError):
    pass


class ServicioAbastecimiento:
    def __init__(self, proveedores: list[Proveedor], lotes: list[Lote],
                 hoy: Optional[date] = None, auto_avance: bool = True):
        self.precios_unitarios_uf = {}
        self.cantidades_por_piso_tipo = {}
        self.lock = RLock()
        self.inventario = Inventario()
        self.proveedores = {p.id: p for p in proveedores}
        self.lotes = {l.id: l.model_copy(deep=True) for l in lotes}
        for l in self.lotes.values():
            if l.proveedor_id not in self.proveedores:
                raise ValueError(f"Lote {l.id}: proveedor {l.proveedor_id} no existe")
        self.hoy = hoy or min(l.fecha_entrega for l in self.lotes.values()) - timedelta(days=7)
        # en simulación, cada lote llega en su fecha y el certificado sale en su fecha estimada
        self.auto_avance = auto_avance
        self.eventos: list[EventoAbastecimiento] = []
        self.novedades: list[Novedad] = []
        self._ultima_alerta: dict[str, tuple[Optional[Motivo], Optional[date]]] = {}
        # Suscriptores opcionales: reciben cada novedad ya aplicada (p.ej. reevaluación).
        self.al_registrar: list = []
        self.al_corte_inventario: list = []

    # ---------- consultas ----------
    def lote(self, lote_id: str) -> Lote:
        if lote_id not in self.lotes:
            raise LoteNoEncontrado(lote_id)
        return self.lotes[lote_id]

    def resumen_lotes(self) -> list[dict]:
        out = []
        for l in self.lotes.values():
            prov = self.proveedores[l.proveedor_id]
            disp = reglas.fecha_disponible(l, prov, self.hoy)
            out.append({
                "id": l.id, "material": l.material.value, "proveedor": prov.nombre,
                "partidas": l.partidas, "estado": reglas.estado(l, self.hoy).value,
                "fecha_necesaria": l.fecha_necesaria, "fecha_entrega": l.fecha_entrega,
                "fecha_disponible_estimada": disp,
                "fecha_disponible_confirmada": reglas.fecha_disponible_confirmada(l),
                "en_riesgo": reglas.en_riesgo(l, prov, self.hoy),
            })
        return out

    def eventos_desde(self, despues_de: Optional[str] = None) -> list[EventoAbastecimiento]:
        """Eventos posteriores al id dado (para que el agente pida solo lo nuevo)."""
        if not despues_de:
            return list(self.eventos)
        ids = [e.id for e in self.eventos]
        if despues_de not in ids:
            return list(self.eventos)
        return self.eventos[ids.index(despues_de) + 1:]

    # ---------- entradas ----------
    def registrar(self, novedad: Novedad) -> list[EventoAbastecimiento]:
        lote = self.lote(novedad.lote_id)
        prov = self.proveedores[lote.proveedor_id]
        if novedad.fecha > self.hoy:
            self.hoy = novedad.fecha
        self.novedades.append(novedad)

        if isinstance(novedad, AtrasoDespacho):
            lote.fecha_entrega += timedelta(days=novedad.dias)
        elif isinstance(novedad, DemoraCertificado):
            lote.demora_certificado += novedad.dias
            if lote.fecha_llegada:
                lote.fecha_certificado = None  # se recalcula con la demora
        elif isinstance(novedad, Llegada):
            lote.fecha_llegada = novedad.fecha
            if not lote.requiere_certificado:
                lote.fecha_certificado = None
        elif isinstance(novedad, CertificadoEmitido):
            lote.fecha_certificado = novedad.fecha
        elif isinstance(novedad, EnsayoRechazado):
            lote.rechazado = True
            lote.fecha_certificado = None
        elif isinstance(novedad, ReposicionConfirmada):
            lote.rechazado = False
            lote.fecha_llegada = None
            lote.fecha_certificado = None
            lote.demora_certificado = 0
            lote.fecha_entrega = novedad.nueva_fecha_entrega

        detalle = novedad.nota or None
        ev = self._evaluar(lote, prov, detalle)
        for suscriptor in list(self.al_registrar):
            suscriptor(novedad)
        return [ev] if ev else []

    def avanzar_hasta(self, fecha: date) -> list[EventoAbastecimiento]:
        """Mueve el reloj día a día; con auto_avance, llegadas y certificados ocurren solos."""
        nuevos: list[EventoAbastecimiento] = []
        while self.hoy < fecha:
            self.hoy += timedelta(days=1)
            for l in self.lotes.values():
                if self.auto_avance and not l.rechazado:
                    prov = self.proveedores[l.proveedor_id]
                    if l.fecha_llegada is None and l.fecha_entrega <= self.hoy:
                        l.fecha_llegada = l.fecha_entrega
                    if (l.fecha_llegada and l.requiere_certificado and l.fecha_certificado is None
                            and reglas.fecha_certificado_estimada(l, prov) <= self.hoy):
                        l.fecha_certificado = self.hoy
                ev = self._evaluar(l, self.proveedores[l.proveedor_id])
                if ev:
                    nuevos.append(ev)
        return nuevos

    # ---------- núcleo ----------
    def _evaluar(self, lote: Lote, prov: Proveedor,
                 detalle: Optional[str] = None) -> Optional[EventoAbastecimiento]:
        hoy = self.hoy
        anterior = self._ultima_alerta.get(lote.id)

        if not reglas.en_riesgo(lote, prov, hoy):
            if anterior and anterior[0] is not None:
                self._ultima_alerta[lote.id] = (None, None)
                partidas = ", ".join(lote.partidas)
                liberado = reglas.fecha_liberacion(lote)
                if liberado:
                    uso = reglas.fecha_disponible(lote, prov, hoy)  # acero: día siguiente a liberarse
                    atraso = max(0, (uso - lote.fecha_necesaria).days)
                    desde = "" if uso == liberado else f", se usa desde el {uso}"
                    texto = (f"{lote.id} liberado el {liberado}{desde}; {partidas} "
                             + (f"queda con {atraso} días de atraso" if atraso else "parte a tiempo"))
                    return self._emitir(lote, prov, EstadoAlerta.resuelta, None, uso,
                                        detalle or texto, atraso)
                disp = reglas.fecha_disponible(lote, prov, hoy)
                return self._emitir(lote, prov, EstadoAlerta.resuelta, None, disp,
                                    detalle or f"{lote.id} vuelve a llegar a tiempo para {partidas}", 0)
            return None

        mot = reglas.motivo(lote, hoy)
        disp = reglas.fecha_disponible(lote, prov, hoy)
        # no repetir: misma fecha disponible ya avisada (aunque cambie el estado interno)
        if anterior and anterior[0] is not None and anterior[1] == disp and \
                (disp is not None or anterior[0] == mot):
            return None
        estado_alerta = EstadoAlerta.actualizada if anterior and anterior[0] else EstadoAlerta.nueva
        self._ultima_alerta[lote.id] = (mot, disp)
        return self._emitir(lote, prov, estado_alerta, mot, disp,
                            detalle or self._detalle(lote, mot, disp))

    def _detalle(self, lote: Lote, mot: Motivo, disp: Optional[date]) -> str:
        partidas = ", ".join(lote.partidas)
        if mot == Motivo.ensayo_rechazado:
            return f"{lote.id} no pasó el ensayo; no se puede usar y la reposición no tiene fecha"
        if mot == Motivo.certificado_pendiente:
            if disp is None:
                return f"{lote.id} espera certificado sin fecha de uso confirmada para {partidas}"
            return f"{lote.id} espera certificado hasta {disp}; {partidas} parte {lote.fecha_necesaria}"
        return f"{lote.id} estará disponible {disp}; {partidas} parte {lote.fecha_necesaria}"

    def _emitir(self, lote, prov, estado_alerta, mot, disp, detalle,
                atraso: Optional[int] = None) -> EventoAbastecimiento:
        if estado_alerta != EstadoAlerta.resuelta:
            atraso = reglas.dias_atraso(lote, disp)
        sev = Severidad.baja if estado_alerta == EstadoAlerta.resuelta else reglas.severidad(atraso)
        ev = EventoAbastecimiento(
            id=f"EV-{len(self.eventos) + 1:03d}", estado_alerta=estado_alerta,
            fecha_deteccion=self.hoy, lote_id=lote.id, material=lote.material,
            proveedor=prov.nombre, partidas_afectadas=list(lote.partidas), motivo=mot,
            fecha_necesaria=lote.fecha_necesaria, fecha_disponible_estimada=disp,
            dias_atraso=atraso,
            severidad=sev, detalle=detalle,
        )
        self.eventos.append(ev)
        return ev
