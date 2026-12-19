"""Valor referencial del alcance logístico y comparación de cotizaciones por lote."""
from decimal import Decimal, ROUND_HALF_UP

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


def presupuesto(svc, cotizaciones):
    precios = svc.precios_unitarios_uf
    detalle, excluidos = [], []
    base = expuesto = variacion = Decimal(0)
    for lote in svc.lotes.values():
        if lote.material == TipoMaterial.acero:
            clave, cantidad, unidad = "acero_kg", lote.cantidad_kg, "kg"
        elif lote.material == TipoMaterial.hormigon and lote.hormigon_muros_m3 is not None:
            clave, cantidad, unidad = "hormigon_muros_m3", lote.hormigon_muros_m3, "m3"
        elif lote.material == TipoMaterial.hormigon and lote.hormigon_losas_m3 is not None:
            clave, cantidad, unidad = "hormigon_losas_m3", lote.hormigon_losas_m3, "m3"
        else:
            excluidos.append(lote.id)
            continue
        if cantidad is None or not precios.get(clave):
            excluidos.append(lote.id)
            continue
        precio = Decimal(str(precios[clave]))
        volumen = Decimal(str(cantidad))
        valor = precio * volumen
        riesgo = reglas.en_riesgo(lote, svc.proveedores[lote.proveedor_id], svc.hoy)
        base += valor
        if riesgo:
            expuesto += valor
        oferta = cotizaciones.get(lote.id)
        delta = None
        if oferta:
            delta = volumen * (oferta.precio_unitario_uf - precio) + oferta.adicional_uf
            variacion += delta
        detalle.append(dict(lote=lote.id, cantidad=cantidad, unidad=unidad, en_riesgo=riesgo,
                            precio_base_uf=str(precio), base_uf=monto(valor), cotizacion=oferta,
                            variacion_uf=monto(delta) if oferta else None))
    invalidos = set(cotizaciones) - {fila["lote"] for fila in detalle}
    if invalidos:
        raise ValueError("Sin base comparable para " + ", ".join(sorted(invalidos)))
    supuestos = []
    if any(f["unidad"] == "m3" and svc.lotes[f["lote"]].hormigon_losas_m3 is not None for f in detalle):
        supuestos.append("Vigas valorizadas al precio de losas: el Anexo AB no trae precio de vigas")
    return dict(fecha=svc.hoy, fuente=precios.get("fuente"), lotes=detalle, excluidos=excluidos,
                supuestos=supuestos,
                base_uf=monto(base) if detalle else None,
                en_riesgo_uf=monto(expuesto) if detalle else None,
                variacion_uf=monto(variacion) if cotizaciones else None,
                escenario_uf=monto(base + variacion) if cotizaciones else None)
