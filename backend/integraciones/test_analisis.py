"""Ajustar, panel «Ver análisis del agente», tabla de costos y diagnóstico, por la API.

Mismo caso que test_api.py (2 pisos, HO-P2 atrasado 20 días). CP-SAT con límite de tiempo no es
determinista: las pruebas comparan contra la propuesta del motor en vez de suponer cifras.
"""
from datetime import timedelta

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")
from fastapi.testclient import TestClient

from backend.abastecimiento import reglas
from constructiq.agents.feedback import HYPOTHESIS_KINDS, FeedbackConstraints
from constructiq.domain.models import ApprovalStatus

from .ajuste import NOMBRES_HIPOTESIS, tipo_hipotesis
from .analisis import NO_APLICA
from .api import crear_app_demo
from .test_api import FRASE_PROPUESTA, RAPIDO, enviar

GRUA = "La grúa no funciona por 10 días"


@pytest.fixture
def app():
    return crear_app_demo(**RAPIDO)


@pytest.fixture
def cliente(app):
    return TestClient(app)


def sesion_de(cliente):
    """La sesión vigente de la demo (la que atiende el router)."""
    return cliente.app.state.sesion()


def ajustar(cliente, propuesta_id, texto, mid="AJ-1", remitente="jefe_obra"):
    return cliente.post("/terreno/ajustar", json=dict(mensaje_id=mid, propuesta_id=propuesta_id,
                                                      remitente=remitente, texto=texto))


def hipotesis(cliente, propuesta_id, tipo, mid):
    return cliente.post("/terreno/hipotesis", json=dict(mensaje_id=mid, propuesta_id=propuesta_id,
                                                        remitente="jefe_obra", tipo=tipo)).json()


def revisar_respuesta_de_hipotesis(h, nueva, tipo):
    """«Evalué» solo si la traza registra la evaluación; si no, el motivo real (nunca el genérico)."""
    nombre = NOMBRES_HIPOTESIS[tipo]
    evaluada = any(tipo_hipotesis((t.get("detail") or {}).get("id")) == tipo
                   for t in nueva.trace if t.get("action") == "hipotesis_evaluada")
    assert h["resumen"].startswith(f"Evalué {nombre}" if evaluada else f"No evalué {nombre}:"), h["resumen"]
    assert "pedido 6" not in h["resumen"]
    detencion = [t["detail"] for t in nueva.trace if t.get("action") == "detencion"]
    if not evaluada and detencion and detencion[-1].get("reason") == "tiempo de calculo agotado":
        assert "se acabó el tiempo de cálculo antes de evaluarla" in h["resumen"]


def analisis(cliente, propuesta_id, remitente="jefe_obra"):
    return cliente.get(f"/terreno/propuesta/{propuesta_id}/analisis", params=dict(remitente=remitente))


def dias(horas):
    d = round(horas / 24, 1)
    return int(d) if d == int(d) else d


# ---------------------------------------------------------------------- ajustar
def test_ajustar_propuesta_de_material(cliente):
    sesion = sesion_de(cliente)
    chat = enviar(cliente, FRASE_PROPUESTA).json()
    assert chat["estado"] == "propuesta"
    pid = original = chat["propuesta_id"]
    novedades = len(sesion.svc.novedades)

    r = ajustar(cliente, pid, "No puedo gastar más de 800 mil")
    assert r.status_code == 200
    a = r.json()
    # Integracion.proponer recibe las condiciones (PR #21): recalcula y la propuesta nueva reemplaza
    # a la anterior, sin registrar otra novedad.
    assert a["estado"] == "propuesta", a["texto"]
    assert a["recalculado"] is True and a["reemplaza"] == pid and a["propuesta_id"] != pid
    assert a["condiciones"] == ["costo adicional ≤ $800.000"] and a["no_entendido"] == []
    assert a["resumen"].startswith("Recalculé con costo adicional ≤ $800.000.") and "No entendí" not in a["resumen"]
    assert all(o["costo_clp"] <= 800_000 for o in a["alternativas"])
    pa = a["propuesta_id"]
    assert sesion.condiciones[pa].max_incremental_cost_clp == 800_000
    assert sesion.motor.proposals[pid].status == ApprovalStatus.SUPERSEDED
    assert len(sesion.svc.novedades) == novedades
    jefe = [t["detail"] for t in sesion.motor.proposals[pa].trace if t.get("action") == "restricciones_jefe_obra"]
    assert jefe and jefe[0]["detalle"] == ["costo incremental <= 800,000 CLP"]
    viejo = cliente.post("/terreno/aprobar", json=dict(propuesta_id=pid, alternativa_id="A1", remitente="jefe_obra"))
    assert viejo.status_code == 409  # la reemplazada no se aprueba

    # Con una frase que no se entiende: se aplica lo demás y se dice qué no se entendió.
    b = ajustar(cliente, pa, "Hasta 1 millón; tiene que terminar antes del 30 de mayo", mid="AJ-2").json()
    assert b["no_entendido"] == ["tiene que terminar antes del 30 de mayo"]
    assert "No entendí: «tiene que terminar antes del 30 de mayo»" in b["resumen"]
    assert b["condiciones"] == ["costo adicional ≤ $1.000.000"]  # el tope nuevo reemplaza al anterior
    assert b["reemplaza"] == pa
    pid = b["propuesta_id"]

    # Ambiguo: se pregunta y la propuesta no cambia.
    c = ajustar(cliente, pid, "como 800", mid="AJ-3").json()
    assert c["estado"] == "falta_dato" and "«como 800»" in c["preguntas"][0]
    assert c["alternativas"] == [] and sesion.condiciones[pid].max_incremental_cost_clp == 1_000_000

    # Cada mensaje_id una sola vez; remitentes autorizados.
    assert ajustar(cliente, original, "No puedo gastar más de 800 mil").json()["repetido"]
    assert ajustar(cliente, original, "otro texto").status_code == 409
    assert ajustar(cliente, pid, "hasta 800 mil", mid="WA-0001").status_code == 409  # id ya usado en /mensaje
    assert ajustar(cliente, pid, "hasta 800 mil", mid="AJ-9", remitente="intruso").status_code == 403

    # La aprobación sigue pasando por el jefe de obra, el veto y las condiciones.
    opcion = b["alternativas"][0]
    ok = cliente.post("/terreno/aprobar", json=dict(propuesta_id=pid, alternativa_id=opcion["alternativa_id"],
                                                    remitente="jefe_obra"))
    assert ok.status_code == 200 and ok.json()["version"] == 2
    assert ajustar(cliente, pid, "hasta 800 mil", mid="AJ-10").status_code == 409  # ya no está vigente


def test_ajustar_evento_directo_recalcula_y_reemplaza(cliente):
    sesion = sesion_de(cliente)
    chat = enviar(cliente, GRUA, mid="G-1").json()
    assert chat["estado"] in ("propuesta", "sin_propuesta") and chat["propuesta_id"]
    anterior = chat["propuesta_id"]

    a = ajustar(cliente, anterior, "Hasta 800 mil y sin horas extra", mid="G-2").json()
    assert a["recalculado"] is True and a["reemplaza"] == anterior and a["propuesta_id"] != anterior
    assert a["resumen"].startswith("Recalculé con costo adicional ≤ $800.000 y sin turno extendido.")
    nueva = sesion.motor.proposals[a["propuesta_id"]]
    assert sesion.motor.proposals[anterior].status == ApprovalStatus.SUPERSEDED
    jefe = [t["detail"] for t in nueva.trace if t.get("action") == "restricciones_jefe_obra"]
    assert jefe and jefe[0]["detalle"] == ["sin extended_shift", "costo incremental <= 800,000 CLP"]
    ofrecidas = {o["alternativa_id"] for o in a["alternativas"]}
    for alt in nueva.alternatives:
        if alt.id in ofrecidas:
            assert alt.cost_clp <= 800_000 and not (alt.hypothesis_id or "").startswith("H-shift")

    # La propuesta reemplazada no se aprueba.
    viejo = cliente.post("/terreno/aprobar", json=dict(propuesta_id=anterior, alternativa_id="A1",
                                                       remitente="jefe_obra"))
    assert viejo.status_code == 409

    # Un tipo que el investigador no deriva de la cadena crítica no recalcula: lo dice y ya.
    aplicables = sesion._aplicables(nueva)
    no_aplica = next(k for k in HYPOTHESIS_KINDS if k not in aplicables)
    n = hipotesis(cliente, a["propuesta_id"], no_aplica, "G-N")
    assert n["estado"] == "sin_cambios" and n["propuesta_id"] == a["propuesta_id"] and not n.get("reemplaza")
    assert n["resumen"].startswith(f"No evalué {NOMBRES_HIPOTESIS[no_aplica]}: {NO_APLICA.lower()}")
    tipo = next(iter(sorted(aplicables - {"extended_shift"})), None)  # el turno extendido lo excluyó el jefe
    if tipo is None:
        return

    # Hipótesis a pedido: recalcula con solo ese tipo, con tiempo para evaluarla, y dice qué pasó.
    h = hipotesis(cliente, a["propuesta_id"], tipo, "G-3")
    assert h["reemplaza"] == a["propuesta_id"] and h["condiciones"] == a["condiciones"]
    revisar_respuesta_de_hipotesis(h, sesion.motor.proposals[h["propuesta_id"]], tipo)
    ultima = sesion.motor.proposals[h["propuesta_id"]]
    assert sesion.condiciones[ultima.id].forbid_kinds == ["extended_shift"]  # la exploración no queda como condición

    # Una condición que ninguna alternativa cumple bloquea la aprobación (además del veto).
    if ultima.status == ApprovalStatus.PROPOSED and h["alternativas"]:
        sesion.condiciones[ultima.id] = FeedbackConstraints(max_makespan_h=ultima.baseline_makespan_h - 1)
        r = cliente.post("/terreno/aprobar", json=dict(propuesta_id=ultima.id,
                                                       alternativa_id=h["alternativas"][0]["alternativa_id"],
                                                       remitente="jefe_obra"))
        assert r.status_code == 409 and "no cumple tus condiciones" in r.json()["detail"]


# ---------------------------------------------------------------------- panel
def test_panel_del_analisis(cliente):
    chat = enviar(cliente, FRASE_PROPUESTA).json()
    pid = chat["propuesta_id"]
    sesion = sesion_de(cliente)
    propuesta = sesion.motor.proposals[pid]
    r = analisis(cliente, pid)
    assert r.status_code == 200
    a = r.json()
    assert a["origen"] == "abastecimiento" and a["estado"] == "PROPOSED"
    metricas = next(t for t in propuesta.trace if t["type"] == "run_metrics")
    assert a["ruta"] == metricas["path"] and a["tiempos"]["solver_s"] == metricas["solver_time_s"]

    # Actividad: herramientas y transiciones en orden de hora, con estado y duración de la traza.
    horas = [p["hora"] for p in a["pasos"]]
    assert horas == sorted(horas) and [p["orden"] for p in a["pasos"]] == list(range(1, len(horas) + 1))
    cp = next(p for p in a["pasos"] if p["nombre"] == "run_cp_sat")
    traza_cp = next(t for t in propuesta.trace if t.get("tool") == "run_cp_sat")
    assert cp["estado"] == "ok" and cp["duracion_ms"] == traza_cp["duration_ms"] and cp["agente"] == "Matemático"
    assert any(p["tipo"] == "transicion" and p["nombre"] == "VERIFYING → PROPOSED" for p in a["pasos"])
    assert sum(d["accion"] == "validacion" for d in a["decisiones"]) == 1  # agrupadas
    assert any(d["accion"] == "recuperacion" for d in a["decisiones"])

    # Alternativas: todas, con lo que el chat ofreció y por qué no lo demás.
    assert [x["id"] for x in a["alternativas"]] == [x.id for x in propuesta.alternatives]
    assert {x["id"] for x in a["alternativas"] if x["ofrecida"]} == {o["alternativa_id"] for o in chat["alternativas"]}
    assert all(x["motivo"] for x in a["alternativas"] if not x["ofrecida"])
    for x, alt in zip(a["alternativas"], propuesta.alternatives):
        s = alt.schedule
        assert x["solver"]["estado"] == s.solver_status.value and x["solver"]["brecha"] == s.gap
        assert x["plazo_h"] == alt.makespan_h and x["cambios"] == alt.n_changes

    # Restricciones: el lote atrasado con su disponibilidad del servicio de abastecimiento.
    svc = sesion.svc
    lote = svc.lote("HO-P2")
    disponible = reglas.fecha_disponible(lote, svc.proveedores[lote.proveedor_id], svc.hoy)
    assert any(r["tipo"] == "suministro" and r["detalle"].startswith("Hormigón de muros, piso 2 (HO-P2)") and disponible.isoformat() in r["detalle"]
               for r in a["restricciones"])
    assert a["verificaciones"] and all(v["aprobado"] for v in a["verificaciones"])
    assert "lexicográfico" in a["fundamentos"]["objetivo"].lower() and a["utilizacion"] is None

    assert analisis(cliente, pid, remitente="intruso").status_code == 403
    assert analisis(cliente, "PR-no-existe").status_code == 409


def test_tabla_de_costos_y_riesgos(cliente, monkeypatch):
    monkeypatch.delenv("CONSTRUCTIQ_COSTO_DIARIO_CLP", raising=False)
    pid = enviar(cliente, FRASE_PROPUESTA).json()["propuesta_id"]
    propuesta = sesion_de(cliente).motor.proposals[pid]
    sin = analisis(cliente, pid).json()
    assert [c["id"] for c in sin["costos"]] == [a.id for a in propuesta.alternatives]  # pasivo incluido
    assert sin["costos"][0]["id"] == "A0"
    # Sin la variable, el mismo costo diario que el chat y el párrafo del ahorro: la simulación de gastos
    # generales de abastecimiento (50 % evitable de la referencia), con su fuente a la vista.
    escenario = sesion_de(cliente).integracion.abastecimiento.escenario_ahorro
    assert sin["costo_diario_clp"] == round(escenario.diario_en_pesos())
    assert sin["costo_diario_fuente"].startswith("simulación: 50 % evitable")
    assert all(c["costo_atraso_clp"] is not None for c in sin["costos"])
    # Sin escenario ni variable, el costo del atraso queda «Sin dato».
    monkeypatch.setattr(sesion_de(cliente).integracion.abastecimiento, "escenario_ahorro", None)
    nada = analisis(cliente, pid).json()
    assert all(c["costo_atraso_clp"] is None and c["costo_total_clp"] is None for c in nada["costos"])
    assert nada["costo_diario_clp"] is None and any("Sin dato" in s for s in nada["supuestos"])
    monkeypatch.undo()

    monkeypatch.setenv("CONSTRUCTIQ_COSTO_DIARIO_CLP", "1.000.000")
    con = analisis(cliente, pid).json()
    assert con["costo_diario_clp"] == 1_000_000
    for c, alt in zip(con["costos"], propuesta.alternatives):
        atraso_h = max(0, alt.makespan_h - propuesta.baseline_makespan_h)
        assert c["atraso_residual_dias"] == dias(atraso_h)
        assert c["costo_atraso_clp"] == round(atraso_h / 24 * 1_000_000)
        conocido = alt.economics.get("cost_known", True) is not False
        assert c["sobrecosto_clp"] == (alt.cost_clp if conocido else None)
        if conocido:
            assert c["costo_total_clp"] == alt.cost_clp + c["costo_atraso_clp"]
        assert c["partidas_modificadas"] == alt.n_changes
        # Riesgo logístico: el nivel sale de la holgura con el criterio publicado, nunca supuesto.
        h = c["riesgo"]["holgura_dias"]
        if h is not None:
            esperado = "vetada" if h < 0 else "alto" if h < 1 else "medio" if h <= 3 else "bajo"
            assert c["riesgo"]["nivel"] == esperado and c["riesgo"]["lote"] in c["riesgo"]["detalle"]
    assert any(d["lote"] == "HO-P2" for d in con["dependencias"])
    assert any("AC-P1" in e for e in con["evidencia_pendiente"])  # entrega vencida que el motor supuso recibida


# ---------------------------------------------------------------------- diagnóstico
def test_diagnostico_cuando_queda_atraso(cliente):
    chat = enviar(cliente, FRASE_PROPUESTA).json()
    pid = chat["propuesta_id"]
    propuesta = sesion_de(cliente).motor.proposals[pid]
    ofrecidas = [a for a in propuesta.alternatives if a.id in {o["alternativa_id"] for o in chat["alternativas"]}]
    mejor = min(ofrecidas, key=lambda a: (a.makespan_h, a.cost_clp))
    residual = mejor.makespan_h - propuesta.baseline_makespan_h
    d = chat["diagnostico"]
    if residual <= 0:
        assert d is None
        pytest.skip("Esta corrida recuperó todo el atraso: no hay diagnóstico que revisar")
    impacto = propuesta.passive_makespan_h - propuesta.baseline_makespan_h
    assert d["impacto_dias"] == dias(impacto) and d["atraso_residual_dias"] == dias(residual)
    assert d["texto"].startswith(f"Impacto estimado: {dias(impacto)} días.")
    assert d["sin_mejora"] == (propuesta.passive_makespan_h - mejor.makespan_h <= 0)
    # En el chat, una sola línea de diagnóstico; el detalle completo va al panel (ver el final).
    assert "\n" not in d["linea"] and d["linea"] in chat["texto"].splitlines()
    assert d["linea"].endswith("Detalle en «Ver análisis del agente».")
    assert chat["nota_calculo"] is None or d["linea"].startswith(chat["nota_calculo"])
    assert d["texto"] not in chat["texto"] and "Por qué no hay más" not in chat["texto"]
    # El motivo sale tal cual de la traza (con tildes para mostrarlo).
    acciones = {t["action"]: t["detail"] for t in propuesta.trace if t.get("type") == "decision"}
    if "detencion" in acciones:
        assert d["motivo"].replace("á", "a").replace("ó", "o") == acciones["detencion"]["reason"]
    elif "sin_mejoras" in acciones:
        assert d["motivo"] == "ninguna hipótesis mejora el plazo"
    if "restricciones_activas" in acciones:
        assert d["restriccion_activa"].startswith(f"Cadena crítica de {acciones['restricciones_activas']['length']}")
    assert [b["tipo"] for b in d["botones"]] == list(HYPOTHESIS_KINDS)
    assert analisis(cliente, pid).json()["diagnostico"]["texto"] == d["texto"]
    # Solo tienen botón las hipótesis que el investigador deriva de la cadena crítica; las demás, atenuadas.
    aplicables = sesion_de(cliente)._aplicables(propuesta)
    for b in d["botones"]:
        assert b["habilitado"] == b["recalcula"] == (b["tipo"] in aplicables)
        if b["tipo"] not in aplicables:
            assert b["nota"] == NO_APLICA
    tipo = next((k for k in HYPOTHESIS_KINDS if k in aplicables), None)
    if tipo is None:
        return

    # Propuesta de material: la hipótesis recalcula con Integracion.proponer(constraints=...) (PR #21).
    h = hipotesis(cliente, pid, tipo, "H-1")
    assert h["recalculado"] is True and h["reemplaza"] == pid and h["propuesta_id"] != pid
    revisar_respuesta_de_hipotesis(h, sesion_de(cliente).motor.proposals[h["propuesta_id"]], tipo)
    assert propuesta.status == ApprovalStatus.SUPERSEDED


def test_chat_trae_ajustar_y_panel(cliente):
    html = cliente.get("/terreno/chat").text
    for esperado in ("Ajustar", "Ver análisis del agente", "/terreno/ajustar", "/terreno/hipotesis", "/analisis?remitente=",
                     "Plazo vs costo", "Costos y riesgos", "Fundamentos matemáticos", "Sin dato",
                     "el motor todavía no informa el avance en vivo"):
        assert esperado in html, esperado
