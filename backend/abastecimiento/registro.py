"""Una base SQLite por obra. Las demos pueden seguir aisladas en memoria."""
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import date

from .acciones import Plan


class Registro:
    def __init__(self, ruta=None):
        self.ruta = ruta
        self.memoria = Plan()
        if ruta:
            with closing(sqlite3.connect(ruta)) as db:
                db.execute("CREATE TABLE IF NOT EXISTS acciones (id TEXT PRIMARY KEY, datos TEXT NOT NULL)")

    @contextmanager
    def abrir(self, escritura=False):
        if not self.ruta:
            yield self.memoria
            return
        with closing(sqlite3.connect(self.ruta)) as db, db:
            db.execute("BEGIN IMMEDIATE" if escritura else "BEGIN")
            plan = Plan()
            for clave, texto in db.execute("SELECT id, datos FROM acciones"):
                datos = json.loads(texto)
                datos["limite"] = date.fromisoformat(datos["limite"])
                for paso in datos["historial"]:
                    paso["fecha"] = date.fromisoformat(paso["fecha"])
                plan.acciones[clave] = datos
            versiones = {k: a["version"] for k, a in plan.acciones.items()}
            yield plan
            if escritura:
                for clave, accion in plan.acciones.items():
                    if versiones.get(clave) != accion["version"]:
                        db.execute("INSERT INTO acciones VALUES (?, ?) ON CONFLICT(id) "
                                   "DO UPDATE SET datos=excluded.datos",
                                   (clave, json.dumps(accion, default=date.isoformat)))
