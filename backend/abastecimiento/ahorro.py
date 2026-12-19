"""Simulación de gastos generales evitables, independiente de las primas del motor."""
from decimal import Decimal, ROUND_HALF_UP
from os import environ

from pydantic import BaseModel, ConfigDict, Field


class EscenarioAhorro(BaseModel):
    """Referencia de Mancilla (2021), tabla 2.15, figura 4.44 y anexo LLL. El porcentaje es hipotético."""
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    gastos_uf: Decimal = Field(default=Decimal("42453.25"), ge=0, max_digits=16, decimal_places=4)
    uf_base_clp: Decimal = Field(default=Decimal("22313.43"), gt=0, max_digits=12, decimal_places=2)
    plazo_dias: int = Field(default=551, gt=0)
    evitable_pct: Decimal = Field(default=Decimal("50"), ge=0, le=100, decimal_places=4)

    costo_diario_clp: int | None = Field(default=None, ge=0)
    uf_configurada: bool = False

    @classmethod
    def desde_entorno(cls, *, valor_uf=None, diario=None):
        datos = {campo: environ[clave] for campo in ("gastos_uf", "uf_base_clp", "plazo_dias", "evitable_pct")
                 if (clave := "CONSTRUCTIQ_GG_" + campo.upper()) in environ}
        if valor_uf is not None:
            datos["uf_base_clp"] = valor_uf
        return cls(**datos, costo_diario_clp=diario, uf_configurada=valor_uf is not None)

    def diario_en_pesos(self, tasa=None):
        if self.costo_diario_clp is not None:
            return Decimal(self.costo_diario_clp)
        return self.gastos_uf / self.plazo_dias * self.evitable_pct / 100 * (tasa or self.uf_base_clp)

    def estimar(self, base_h, pasivo_h, alternativa_h):
        """Comparar solo atrasos respecto de la base, sin premiar adelantos."""
        if None in (base_h, pasivo_h, alternativa_h):
            return None
        horas = max(0, pasivo_h - base_h) - max(0, alternativa_h - base_h)
        diario = self.diario_en_pesos() / self.uf_base_clp

        def uf(n):
            return str(n.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

        def pesos(h):
            return int((self.diario_en_pesos() * h / 24).to_integral_value(rounding=ROUND_HALF_UP))

        ahorro = diario * horas / 24
        return dict(simulacion=True, parametros=self.model_dump(mode="json"),
                    horas_evitadas=horas, diario_evitable_uf=uf(diario),
                    diario_evitable_clp_historico=pesos(24),
                    ahorro_bruto_uf=uf(ahorro), ahorro_bruto_clp_historico=pesos(horas))


def resumen_ahorro(estimacion):
    def local(n):
        return str(n).replace(".", ",")

    horas = estimacion["horas_evitadas"]
    duracion = f"{abs(horas)} h" if horas % 24 else f"{abs(horas) // 24} días"
    pct = local(estimacion["parametros"]["evitable_pct"])
    monto = local(estimacion["ahorro_bruto_uf"].lstrip("-"))
    pesos = f"{abs(estimacion['ahorro_bruto_clp_historico']):,}".replace(",", ".")
    concepto = "Sobrecosto estimado" if horas < 0 else "Ahorro bruto estimado"
    efecto = "adicionales" if horas < 0 else "evitados"
    moneda = "CLP de referencia" if estimacion["parametros"].get("uf_configurada") else "CLP históricos"
    diario = estimacion["parametros"].get("costo_diario_clp")
    supuesto = (f"{diario} CLP diarios configurados" if diario is not None
                else f"{pct} % de gastos generales evitables")
    return (f"{concepto} de {monto} UF (${pesos} {moneda}) por {duracion} {efecto} frente al orden vigente. "
            f"Simulación con {supuesto}. El $ de cada opción indica su prima adicional.")
