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


# Tiempos de cálculo de la propuesta. time_budget_s es el plazo global de la corrida y limita todo,
# también a CP-SAT de la reprogramación principal (A1): A1 recibe min(cp_time_s, lo que quede).
# Antes de CP-SAT de A1 corren el corte, el pasivo y el portafolio heurístico (~1,2 s con 12 pisos),
# de ahí MARGEN_PREVIO_A1_S. Con recuperación rápida, A1 primero busca un programa que no atrase el
# término a costo 0 (fast_recovery_share de su tiempo de CP-SAT) y, si lo encuentra y verifica,
# responde sin agotar el presupuesto; si no, sigue la búsqueda general con el tiempo que quede.
# Medición en docs/motor/rendimiento_demo.md (scripts/benchmark_demo.py). Los tiempos 10,5 / 7 / 2
# que midió Ignacio sin recuperación rápida quedan como referencia de benchmark (README).
VARIABLE_TIEMPO = "CONSTRUCTIQ_TERRENO_TIEMPO_S"
VARIABLE_CP = "CONSTRUCTIQ_TERRENO_CP_S"
VARIABLE_HIPOTESIS = "CONSTRUCTIQ_TERRENO_HIPOTESIS_S"
VARIABLE_RAPIDA = "CONSTRUCTIQ_TERRENO_RECUPERACION_RAPIDA"  # 0 la desactiva
VARIABLE_DIFERIR = "CONSTRUCTIQ_TERRENO_DIFERIR_VARIANTES"  # 1 difiere S1/S2 al análisis ampliado
MARGEN_PREVIO_A1_S = 1.5


@dataclass(frozen=True)
class ConfigCalculo:
    time_budget_s: float = 10
    cp_time_s: float = 8
    hypothesis_cp_time_s: float = 1
    recuperacion_rapida: bool = True
    diferir_variantes: bool = False  # opcional: S1/S2 solo en el análisis ampliado si A1 recupera todo
    llm_activo: bool = False  # CONSTRUCTIQ_LLM distinto de none: el orquestador reserva tiempo al final

    @property
    def calculo_s(self) -> float:
        """Plazo de cálculo: el global menos la reserva del LLM, la misma regla (y la única vez) que
        aplica Orchestrator._handle: max(mitad, total − EngineConfig.llm_reserve_s)."""
        if not self.llm_activo:
            return self.time_budget_s
        from constructiq.planning.replanning import EngineConfig
        return max(self.time_budget_s / 2, self.time_budget_s - EngineConfig().llm_reserve_s)

    @property
    def a1_recibe_cp_time(self) -> bool:
        """A1 corre primero: recibe cp_time_s completo si el plazo global cubre lo previo a CP-SAT.

        Con recuperación rápida ese tiempo se reparte: la búsqueda dirigida usa fast_recovery_share y
        la general lo que quede (si la rápida recupera todo y fast_recovery_stop, la general no corre).
        Es una condición nominal: no garantiza el tiempo efectivo, que se registra en la traza
        (limit_s de run_cp_sat y la decisión reprogramacion_resultado). Con LLM activo cuenta el plazo
        de cálculo, sin la reserva de redacción."""
        return self.calculo_s >= self.cp_time_s + MARGEN_PREVIO_A1_S

    def motor_cfg(self) -> dict:
        cfg = dict(cp_time_s=self.cp_time_s, hypothesis_cp_time_s=self.hypothesis_cp_time_s)
        if self.recuperacion_rapida:
            # medido: la búsqueda con la base aprobada como pista termina en ~1-1,3 s; 25 % de 8 s
            # deja margen. Portafolio de 4 órdenes: la pista de la base reemplaza a la heurística.
            cfg.update(fast_recovery=True, fast_hint="base", fast_recovery_share=0.25,
                       fast_recovery_stop=True, n_orders=4, defer_variants=self.diferir_variantes)
        return cfg

    def exhaustivo(self) -> tuple[float, dict]:
        """(time_budget_s, motor_cfg) del análisis ampliado: búsqueda general sin respuesta inmediata.

        Medido (docs/motor/rendimiento_demo.md): con HO-P6 +20 días, 15 / 10 / 3 recuperó 48–120 h en
        ~18 s frente a 0–48 h de la configuración interactiva. La recuperación rápida sigue como primera
        etapa (pista factible), pero sin cortar: la búsqueda general continúa con lo que quede.
        """
        cfg = dict(cp_time_s=max(10.0, self.cp_time_s), hypothesis_cp_time_s=max(3.0, self.hypothesis_cp_time_s))
        if self.recuperacion_rapida:
            cfg.update(fast_recovery=True, fast_hint="base", fast_recovery_share=0.2, fast_recovery_stop=False)
        cfg["defer_variants"] = False  # el análisis ampliado calcula las variantes diferidas
        return max(15.0, self.time_budget_s), cfg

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
        valores["diferir_variantes"] = os.environ.get(VARIABLE_DIFERIR, "0").strip() in ("1", "si", "sí", "true")
        valores["llm_activo"] = os.environ.get("CONSTRUCTIQ_LLM", "none").strip().lower() not in ("", "none")
        c = cls(**valores)
        if not c.a1_recibe_cp_time:
            log.warning("plazo de cálculo %s s (time_budget_s=%s%s) no cubre cp_time_s=%s + %s s previos: CP-SAT "
                        "de la reprogramación recibirá menos tiempo y puede no mejorar el programa pasivo",
                        c.calculo_s, c.time_budget_s, ", con reserva LLM" if c.llm_activo else "",
                        c.cp_time_s, MARGEN_PREVIO_A1_S)
        return c
