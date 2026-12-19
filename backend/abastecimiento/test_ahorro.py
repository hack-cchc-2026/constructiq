import pytest
from pydantic import ValidationError

from .ahorro import EscenarioAhorro, resumen_ahorro


@pytest.mark.parametrize("pct,esperado", [(0,"0.00"),(25,"134.83"),(50,"269.67"),(100,"539.33")])
def test_siete_dias_sin_redondeo_intermedio(pct, esperado):
    resultado = EscenarioAhorro(evitable_pct=pct).estimar(1000, 1168, 1000)
    assert resultado["ahorro_bruto_uf"] == esperado
    assert resultado["horas_evitadas"] == 168


def test_configurable_y_solo_atraso(monkeypatch):
    for k, v in dict(GASTOS_UF="200", PLAZO_DIAS="10", EVITABLE_PCT="50").items():
        monkeypatch.setenv("CONSTRUCTIQ_GG_" + k, v)
    e = EscenarioAhorro.desde_entorno()
    assert e.estimar(100, 112, 80)["ahorro_bruto_uf"] == "5.00"
    assert e.estimar(100, 112, 112)["ahorro_bruto_uf"] == "0.00"
    assert e.estimar(100, None, 112) is None
    assert "Sobrecosto" in resumen_ahorro(e.estimar(100, 112, 136))


@pytest.mark.parametrize("datos", [dict(plazo_dias=0), dict(evitable_pct=-1),
                                  dict(evitable_pct=101), dict(gastos_uf="-1"), dict(gastos_uf="NaN")])
def test_parametros_invalidos(datos):
    with pytest.raises(ValidationError):
        EscenarioAhorro(**datos)


def test_uf_base_del_contrato_sin_redondear_antes_de_convertir():
    r = EscenarioAhorro().estimar(1000, 1168, 1000)
    assert r["parametros"]["uf_base_clp"] == "22313.43"
    assert r["diario_evitable_clp_historico"] == 859599
    assert r["ahorro_bruto_clp_historico"] == 6017190
    assert "269,67 UF ($6.017.190 CLP históricos)" in resumen_ahorro(r)


def test_conversion_configurable_con_fracciones_de_dia(monkeypatch):
    for clave, valor in dict(GASTOS_UF="10", PLAZO_DIAS="1", EVITABLE_PCT="50",
                             UF_BASE_CLP="100.20").items():
        monkeypatch.setenv("CONSTRUCTIQ_GG_" + clave, valor)
    e = EscenarioAhorro.desde_entorno()
    assert e.estimar(100, 112, 100)["ahorro_bruto_clp_historico"] == 251
    assert e.estimar(100, 112, 112)["ahorro_bruto_clp_historico"] == 0
    peor = e.estimar(100, 112, 124)
    assert peor["ahorro_bruto_clp_historico"] == -251
    assert "Sobrecosto estimado de 2,50 UF ($251 CLP históricos)" in resumen_ahorro(peor)


@pytest.mark.parametrize("valor", ["0", "-1", "NaN", "Infinity", "1.234"])
def test_rechaza_uf_base_invalida(valor):
    with pytest.raises(ValidationError):
        EscenarioAhorro(uf_base_clp=valor)
