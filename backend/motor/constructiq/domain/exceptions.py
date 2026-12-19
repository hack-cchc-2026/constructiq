"""Excepciones de dominio."""


class ConstructIQError(Exception):
    """Base."""


class InvalidInputError(ConstructIQError):
    """Datos que violan el contrato canonico (estado INVALID_INPUT)."""


class InfeasibleModelError(ConstructIQError):
    """Se demostro que no existe programa factible."""


class StaleProposalError(ConstructIQError):
    """Propuesta calculada sobre una version obsoleta del proyecto."""


class PermissionDeniedError(ConstructIQError):
    """Un agente intento una accion fuera de sus permisos."""
