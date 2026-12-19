"""Adaptador del caso oficial. Las fechas absolutas son de simulación."""
import json
from datetime import date, timedelta
from pathlib import Path

from .modelos import Lote, Proveedor
from .servicio import ServicioAbastecimiento

ARCHIVO = Path(__file__).resolve().parents[2] / "data" / "caso_base.json"
INICIO = date(2027, 1, 4)


def cargar(ruta=ARCHIVO):
    return json.loads(ruta.read_text(encoding="utf-8"))


def servicio_base(inicio=INICIO, caso=None, losas=False):
    """Lotes por piso. Con losas=True agrega HL-Pn (losa y vigas), usado por la integración."""
    datos = cargar() if caso is None else caso
    cantidades = datos["cantidades_por_piso_tipo"]
    secuencia = datos["secuencia_piso_tipo"]
    desfase = secuencia["desfase_entre_pisos_dias"]["valor"]
    muros = {p["id"]: p for p in secuencia["muros"]["partidas_por_ciclo"]}
    if losas:
        muros.update({p["id"]: p for p in secuencia["losas"]["partidas_por_ciclo"]})

    def comienzo(nombre):
        return max((comienzo(p) + muros[p]["dias"]
                    for p in muros[nombre]["predecesoras"]), default=0)

    plantas = [Proveedor(id=f"HO{i}", nombre=f"Planta {i} (simulada)")
               for i in range(1, datos["recursos"]["proveedores_hormigon"] + 1)]
    if not plantas:
        raise ValueError("Falta proveedor de hormigón")
    acero = Proveedor(id="AC", nombre="Acerera (simulada)", dias_certificado=2)
    lotes = []
    for piso in range(1, datos["demo"]["pisos_tipo"] + 1):
        base = inicio + timedelta(days=(piso - 1) * desfase)
        uso = base + timedelta(days=comienzo("enfierradura_muros"))
        vertido = base + timedelta(days=comienzo("hormigon_muros"))
        lotes.append(Lote(
            id=f"AC-P{piso}", material="acero", proveedor_id=acero.id,
            descripcion="Acero estimado del piso, desde la primera enfierradura",
            cantidad=f'{cantidades["acero_kg"]["valor"]} kg',
            cantidad_kg=int(cantidades["acero_kg"]["valor"]),
            partidas=[f"enfierradura_muros_piso_{piso}"],
            fecha_necesaria=uso, fecha_entrega=uso - timedelta(days=3)))
        lotes.append(Lote(
            id=f"HO-P{piso}", material="hormigon", proveedor_id=plantas[0].id,
            hormigon_muros_m3=cantidades["hormigon_muros_m3"]["valor"],
            descripcion="Hormigón de muros, volumen del piso",
            cantidad=f'{cantidades["hormigon_muros_m3"]["valor"]} m³',
            partidas=[f"hormigon_muros_piso_{piso}"], requiere_certificado=False,
            fecha_necesaria=vertido, fecha_entrega=vertido))
        if losas:
            vigas = (cantidades.get("hormigon_vigas_m3") or {}).get("valor")
            if not isinstance(vigas, (int, float)) or not 0 < vigas < float("inf"):
                raise ValueError("Se requiere un volumen de vigas positivo y finito para crear los lotes HL")
            m3 = cantidades["hormigon_losas_m3"]["valor"] + vigas
            losa = base + timedelta(days=comienzo("hormigon_losa"))
            lotes.append(Lote(
                id=f"HL-P{piso}", material="hormigon", proveedor_id=plantas[0].id,
                hormigon_losas_m3=m3, cantidad=f"{m3} m³",
                descripcion="Hormigón de losa y vigas del piso (se hormigonan juntas)",
                partidas=[f"hormigon_losa_piso_{piso}"], requiere_certificado=False,
                fecha_necesaria=losa, fecha_entrega=losa))
    svc = ServicioAbastecimiento([acero, *plantas], lotes)
    svc.cantidades_por_piso_tipo = cantidades
    svc.precios_unitarios_uf = dict(datos.get("precios_unitarios_uf", {}))
    return svc
