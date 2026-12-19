"""Entrada compatible para levantar la demo integrada con chat, Gerencia y MS Project."""
from backend.integraciones.api import crear_app_demo


def crear_demo():
    return crear_app_demo()
