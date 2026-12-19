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
