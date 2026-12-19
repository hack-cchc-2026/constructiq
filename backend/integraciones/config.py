"""Configuración del canal de terreno: quién puede reportar y aprobar."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

log = logging.getLogger(__name__)
VARIABLE_REMITENTES = "CONSTRUCTIQ_TERRENO_REMITENTES"
REMITENTES_DEMO = {"jefe_obra": "Jefe de obra (demo)"}


@dataclass(frozen=True)
class ConfigTerreno:
    """``remitentes``: id del remitente en el canal -> nombre. Solo ellos reportan y aprueban."""
    remitentes: dict[str, str] = field(default_factory=lambda: dict(REMITENTES_DEMO))

    def autorizado(self, remitente: str) -> bool:
        return remitente in self.remitentes

    @classmethod
    def desde_entorno(cls) -> "ConfigTerreno":
        """Lee ``CONSTRUCTIQ_TERRENO_REMITENTES="id=Nombre;id2=Nombre 2"``; sin ella, el de la demo."""
        valor = os.environ.get(VARIABLE_REMITENTES, "").strip()
        if not valor:
            return cls()
        remitentes = {}
        for par in valor.split(";"):
            rid, _, nombre = par.partition("=")
            if rid.strip():
                remitentes[rid.strip()] = nombre.strip() or rid.strip()
        return cls(remitentes)


# Tiempos de cálculo de la propuesta. time_budget_s es el plazo global de la corrida y limita
# todo, también a CP-SAT de la reprogramación principal (A1): A1 recibe min(cp_time_s, lo que quede).
# Con 5 / 6 / 2 a A1 le quedaban ~4,7 s y en HO-P6 su mejor candidato podía ser el propio programa
# pasivo (scripts/diagnostico_ho_p6.py, docs/motor/diagnostico_ho_p6.md). time_budget_s debe cubrir
# cp_time_s más las variantes de estabilidad (2 × hypothesis_cp_time_s).
VARIABLE_TIEMPO = "CONSTRUCTIQ_TERRENO_TIEMPO_S"
VARIABLE_CP = "CONSTRUCTIQ_TERRENO_CP_S"
VARIABLE_HIPOTESIS = "CONSTRUCTIQ_TERRENO_HIPOTESIS_S"


@dataclass(frozen=True)
class ConfigCalculo:
    time_budget_s: float = 10
    cp_time_s: float = 6
    hypothesis_cp_time_s: float = 2

    @property
    def a1_recibe_cp_time(self) -> bool:
        return self.time_budget_s >= self.cp_time_s + 2 * self.hypothesis_cp_time_s

    def motor_cfg(self) -> dict:
        return dict(cp_time_s=self.cp_time_s, hypothesis_cp_time_s=self.hypothesis_cp_time_s)

    @classmethod
    def desde_entorno(cls) -> "ConfigCalculo":
        base = cls()
        valores = {}
        for campo, variable in (("time_budget_s", VARIABLE_TIEMPO), ("cp_time_s", VARIABLE_CP),
                                ("hypothesis_cp_time_s", VARIABLE_HIPOTESIS)):
            texto = os.environ.get(variable, "").strip()
            if not texto:
                valores[campo] = getattr(base, campo)
                continue
            try:
                valor = float(texto.replace(",", "."))
            except ValueError:
                raise ValueError(f"{variable} debe ser un número de segundos, no {texto!r}") from None
            if valor <= 0:
                raise ValueError(f"{variable} debe ser mayor que cero")
            valores[campo] = valor
        c = cls(**valores)
        if not c.a1_recibe_cp_time:
            log.warning("time_budget_s=%s no cubre cp_time_s=%s + 2 × hypothesis_cp_time_s=%s: CP-SAT de la "
                        "reprogramación recibirá menos tiempo y puede no mejorar el programa pasivo",
                        c.time_budget_s, c.cp_time_s, c.hypothesis_cp_time_s)
        return c
