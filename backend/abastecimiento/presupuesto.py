"""Valor referencial del alcance logístico y comparación de cotizaciones por lote."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from pydantic import BaseModel, ConfigDict, Field

from . import reglas
from .modelos import TipoMaterial


class Cotizacion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    precio_unitario_uf: Decimal = Field(gt=0, max_digits=14, decimal_places=6)
    adicional_uf: Decimal = Field(default=Decimal(0), ge=0, max_digits=14, decimal_places=4)
    referencia: str = Field(min_length=1, max_length=240)


class Escenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cotizaciones: dict[str, Cotizacion]


def monto(valor):
    return format(valor.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP), "f")


def _positivo(valor):
    try:
        n = Decimal(str(valor))
    except InvalidOperation:
        return None
    return n if n.is_finite() and n > 0 else None


def _alcance(pisos):
    return {f"{tipo}-P{p}" for p in range(1, pisos + 1) for tipo in ("AC", "HO", "HL")}


def presupuesto(svc, cotizaciones, *, pisos=None):
    precios = svc.precios_unitarios_uf
    detalle, excluidos = [], []
    cantidades = svc.cantidades_por_piso_tipo
    vigas = _positivo((cantidades.get("hormigon_vigas_m3") or {}).get("valor"))
    alcance = _alcance(pisos) if pisos is not None else None
    totales = {}
    base = expuesto = variacion = Decimal(0)
    for lote in svc.lotes.values():
        if alcance is not None and lote.id not in alcance:
            continue
        if lote.material == TipoMaterial.acero:
            clave, cantidad, unidad = "acero_kg", lote.cantidad_kg, "kg"
        elif lote.material == TipoMaterial.hormigon and lote.hormigon_muros_m3 is not None:
            clave, cantidad, unidad = "hormigon_muros_m3", lote.hormigon_muros_m3, "m3"
        elif lote.material == TipoMaterial.hormigon and lote.hormigon_losas_m3 is not None:
            clave, cantidad, unidad = "hormigon_losas_m3", lote.hormigon_losas_m3, "m3"
        else:
            excluidos.append(lote.id)
            continue
        if _positivo(cantidad) is None or _positivo(precios.get(clave)) is None:
            excluidos.append(lote.id)
            continue
        precio = Decimal(str(precios[clave]))
        volumen = Decimal(str(cantidad))
        componentes = {clave: volumen}
        if clave == "hormigon_losas_m3" and "hormigon_vigas_m3" in cantidades:
            if vigas is None or _positivo(precios.get("hormigon_vigas_m3")) is None:
                excluidos.append(lote.id)
                continue
            # HL es un solo despacho. El redondeo de los ciclos se asigna a la losa.
            if volumen <= vigas:
                excluidos.append(lote.id)
                continue
            componentes = {clave: volumen - vigas, "hormigon_vigas_m3": vigas}
        valor = sum(q * Decimal(str(precios[k])) for k, q in componentes.items())
        for k, q in componentes.items():
            totales[k] = totales.get(k, Decimal(0)) + q
        riesgo = reglas.en_riesgo(lote, svc.proveedores[lote.proveedor_id], svc.hoy)
        base += valor
        if riesgo:
            expuesto += valor
        oferta = cotizaciones.get(lote.id)
        delta = None
        if oferta:
            delta = volumen * oferta.precio_unitario_uf + oferta.adicional_uf - valor
            variacion += delta
        detalle.append(dict(lote=lote.id, cantidad=cantidad, unidad=unidad, en_riesgo=riesgo,
                            componentes={k: str(q) for k, q in componentes.items()},
                            precio_base_uf=str(precio) if len(componentes) == 1 else monto(valor / volumen),
                            base_uf=monto(valor), cotizacion=oferta,
                            variacion_uf=monto(delta) if oferta else None))
    invalidos = set(cotizaciones) - {fila["lote"] for fila in detalle}
    if invalidos:
        raise ValueError("Sin base comparable para " + ", ".join(sorted(invalidos)))
    supuestos = []
    if any(f["unidad"] == "m3" and svc.lotes[f["lote"]].hormigon_losas_m3 is not None for f in detalle):
        if "hormigon_vigas_m3" in totales:
            supuestos.append(f"Cada lote HL incluye {vigas} m³ de vigas. El resto se valoriza como losa.")
        else:
            supuestos.append("Sin desglose de vigas en el caso, se usa el precio de losas para todo HL.")
    return dict(fecha=svc.hoy, fuente=precios.get("fuente"), lotes=detalle, excluidos=excluidos,
                cantidades={k: str(q) for k, q in totales.items()}, supuestos=supuestos,
                base_uf=monto(base) if detalle else None,
                en_riesgo_uf=monto(expuesto) if detalle else None,
                variacion_uf=monto(variacion) if cotizaciones else None,
                escenario_uf=monto(base + variacion) if cotizaciones else None)


# Anexo AB, página impresa 132 de la memoria de Mancilla (2021).
PARTIDAS = {
    "acero_kg": ("Acero A63-42H", "kg", "ACE0001"),
    "hormigon_muros_m3": ("Hormigón de muros", "m³", "20.101.03C"),
    "hormigon_losas_m3": ("Hormigón de losas", "m³", "20.101.05C"),
    "hormigon_vigas_m3": ("Hormigón de vigas", "m³", "20.101.04C"),
    "moldaje_muros_m2": ("Moldaje de muros", "m²", "20.102.02"),
    "moldaje_losas_m2": ("Moldaje de losas", "m²", "20.102.04"),
}


def presupuesto_parcial(svc, materiales, pisos, uf_clp):
    """Seis partidas de obra gruesa. Nunca se extrapola el contrato de 22 pisos."""
    if not pisos:
        return None
    esperados = _alcance(pisos)
    if {f["lote"] for f in materiales["lotes"]} - esperados:
        materiales = presupuesto(svc, {}, pisos=pisos)
    if {f["lote"] for f in materiales["lotes"]} != esperados:
        return None
    cantidades = materiales["cantidades"].copy()
    partidas = []
    total = Decimal(0)
    for clave, (nombre, unidad, codigo) in PARTIDAS.items():
        precio = svc.precios_unitarios_uf.get(clave)
        if clave.startswith("moldaje_"):
            por_piso = _positivo((svc.cantidades_por_piso_tipo.get(clave) or {}).get("valor"))
            if not por_piso:
                return None
            cantidades[clave] = Decimal(str(por_piso)) * pisos
        if _positivo(precio) is None or clave not in cantidades:
            return None
        q = Decimal(cantidades[clave])
        subtotal = q * Decimal(str(precio))
        total += subtotal
        partidas.append(dict(nombre=nombre, codigo=codigo, cantidad=str(q), unidad=unidad,
                             precio_uf=str(precio), subtotal_uf=monto(subtotal)))
    return dict(pisos=pisos, partidas=partidas, total_uf=monto(total), uf_clp=str(uf_clp),
                total_clp=int((total * uf_clp).quantize(Decimal(1), rounding=ROUND_HALF_UP)))
