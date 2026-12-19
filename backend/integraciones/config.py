"""Configuración del canal de terreno: quién puede reportar y aprobar."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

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


# Tiempos de cálculo de la propuesta. time_budget_s es el plazo global de la corrida (también limita a
# CP-SAT de A1). Con recuperación rápida, A1 primero busca un programa que no atrase el término a costo
# 0 y, si lo encuentra y verifica, responde sin agotar el presupuesto; si no, sigue la búsqueda general
# con el tiempo que quede. Medición en docs/motor/rendimiento_demo.md (scripts/benchmark_demo.py).
VARIABLE_TIEMPO = "CONSTRUCTIQ_TERRENO_TIEMPO_S"
VARIABLE_CP = "CONSTRUCTIQ_TERRENO_CP_S"
VARIABLE_HIPOTESIS = "CONSTRUCTIQ_TERRENO_HIPOTESIS_S"
VARIABLE_RAPIDA = "CONSTRUCTIQ_TERRENO_RECUPERACION_RAPIDA"  # 0 la desactiva


@dataclass(frozen=True)
class ConfigCalculo:
    time_budget_s: float = 10
    cp_time_s: float = 8
    hypothesis_cp_time_s: float = 1
    recuperacion_rapida: bool = True

    def motor_cfg(self) -> dict:
        cfg = dict(cp_time_s=self.cp_time_s, hypothesis_cp_time_s=self.hypothesis_cp_time_s)
        if self.recuperacion_rapida:
            # medido: la búsqueda con la base aprobada como pista termina en ~1-1,3 s; 25 % de 8 s
            # deja margen. Portafolio de 4 órdenes: la pista de la base reemplaza a la heurística.
            cfg.update(fast_recovery=True, fast_hint="base", fast_recovery_share=0.25,
                       fast_recovery_stop=True, n_orders=4)
        return cfg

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
        valores["recuperacion_rapida"] = os.environ.get(VARIABLE_RAPIDA, "1").strip() not in ("0", "no", "false")
        return cls(**valores)
