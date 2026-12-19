"""Plan aprobado en XML de MS Project (MSPDI): exportar, volver a leer y descargar desde la demo.

Las pruebas de formato usan un proyecto chico armado a mano (sin solver). Las de la API usan el
caso base con 2 pisos, como test_api.py, y leen las fechas del motor en vez de suponerlas.
"""
from datetime import datetime, timedelta
from pathlib import Path

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from constructiq.domain.models import (Activity, ActivityStatus, CalendarSpec, ExecutionMode, LagBasis,
                                       Precedence, PrecedenceType, Project, Schedule, ScheduledActivity,
                                       TimeBasis, WorkWindow)
from .api import crear_app_demo, crear_router, nueva_sesion
from .msproject import CAMPO_ID, NS, cambios, crear_router_msproject, exportar, leer

INICIO = datetime(2027, 3, 1, 8)  # lunes
RAPIDO = dict(pisos=2, motor_cfg=dict(cp_time_s=2, hypothesis_cp_time_s=1, max_hypotheses=1),
              baseline_s=2, time_budget_s=10)


def _proyecto(calendario: CalendarSpec | None = None) -> Project:
    modo = lambda h, i="BASE": ExecutionMode(id=i, duration_h=h)  # noqa: E731
    return Project(
        id="mini", name="Obra mini", start=INICIO, calendar=calendario or CalendarSpec(),
        activities=[
            Activity(id="P01-ENF", name="enfierradura muros", floor=1, modes=[modo(16)],
                     status=ActivityStatus.COMPLETED, actual_start_h=0, actual_end_h=32, progress=1),
            Activity(id="P01-HOR", name="hormigon muros", floor=1, modes=[modo(8, "CONV"), modo(8, "ACEL")]),
            Activity(id="P01-FRA", name="fraguado", floor=1, time_basis=TimeBasis.PHYSICAL, modes=[modo(24)]),
            Activity(id="P01-MOL", name="moldaje losa", floor=1, modes=[modo(8)]),
            Activity(id="HITO", name="entrega obra gruesa", modes=[modo(0)]),
        ],
        precedences=[
            Precedence(pred="P01-ENF", succ="P01-HOR"),
            Precedence(pred="P01-HOR", succ="P01-FRA", lag_h=24, lag_basis=LagBasis.CALENDAR,
                       mode_lags_h={"CONV": 24, "ACEL": 10}),
            Precedence(pred="P01-HOR", succ="P01-MOL", type=PrecedenceType.SS, lag_h=8),
            Precedence(pred="P01-FRA", succ="HITO", type=PrecedenceType.FF),
        ])


def _programa(version=1, desfase_h=0, modo="ACEL") -> Schedule:
    tramos = [("P01-ENF", "BASE", 0, 32), ("P01-HOR", modo, 48, 56), ("P01-FRA", "BASE", 66, 90),
              ("P01-MOL", "BASE", 72, 80), ("HITO", "BASE", 90, 90)]
    return Schedule(project_id="mini", project_version=version, method="prueba", makespan_h=90 + desfase_h,
                    activities=[ScheduledActivity(activity_id=a, mode_id=m,
                                                  start_h=s + (desfase_h if a != "P01-ENF" else 0),
                                                  end_h=e + (desfase_h if a != "P01-ENF" else 0),
                                                  fixed=a == "P01-ENF")
                                for a, m, s, e in tramos])


def h(n):
    return INICIO + timedelta(hours=n)


# ---------------------------------------------------------------------- formato
def test_ida_y_vuelta_conserva_ids_fechas_dependencias_y_calendario():
    proyecto, programa = _proyecto(), _programa()
    plan = leer(exportar(proyecto, programa))
    tareas = plan.actividades()
    assert set(tareas) == {a.id for a in proyecto.activities}
    assert plan.inicio == INICIO and plan.fin == h(90)

    # Fechas y duraciones: laborales en horas del calendario, físicas en horas corridas.
    hor, fra, hito = tareas["P01-HOR"], tareas["P01-FRA"], tareas["HITO"]
    assert (hor.inicio, hor.fin, hor.duracion_h, hor.transcurrida) == (h(48), h(56), 8, False)
    assert (fra.inicio, fra.fin, fra.duracion_h, fra.transcurrida) == (h(66), h(90), 24, True)
    assert tareas["P01-ENF"].duracion_h == 16  # lunes y martes de 8 a 16
    assert hito.duracion_h == 0 and hito.modo == "BASE"
    assert hor.modo == "ACEL"

    # Dependencias: tipo, desfase (el del modo elegido de la predecesora) y base del desfase.
    por_uid = {t.uid: t.id_constructiq for t in plan.tareas}
    vinculos = {(por_uid[v.predecesora_uid], t.id_constructiq): (v.tipo, v.desfase_h, v.base)
                for t in tareas.values() for v in t.predecesoras}
    assert vinculos == {
        ("P01-ENF", "P01-HOR"): (PrecedenceType.FS, 0, LagBasis.WORKING),
        ("P01-HOR", "P01-FRA"): (PrecedenceType.FS, 10, LagBasis.CALENDAR),
        ("P01-HOR", "P01-MOL"): (PrecedenceType.SS, 8, LagBasis.WORKING),
        ("P01-FRA", "HITO"): (PrecedenceType.FF, 0, LagBasis.WORKING),
    }
    # Los UID son la posición en el proyecto: se mantienen entre versiones.
    assert [tareas[a.id].uid for a in proyecto.activities] == [1, 2, 3, 4, 5]

    # Calendario: el mismo de lunes a viernes de 8 a 16.
    assert plan.calendario_uid == 1
    assert plan.calendarios[0].spec().weekly_windows == proyecto.calendar.weekly_windows


def test_restricciones_avance_y_agrupacion_por_piso():
    plan = leer(exportar(_proyecto(), _programa()))
    tareas = plan.actividades()
    # Pendientes: "No comenzar antes del" en el inicio aprobado. Terminadas: avance real.
    assert tareas["P01-HOR"].inicio_minimo == h(48)
    assert tareas["P01-ENF"].inicio_minimo is None and tareas["P01-ENF"].porcentaje == 100
    resumen = [t for t in plan.tareas if t.resumen]
    assert [(t.nombre, t.nivel, t.inicio, t.fin) for t in resumen] == [("Piso 1", 1, h(0), h(90))]
    assert {t.nivel for t in tareas.values() if t.id_constructiq.startswith("P01")} == {2}
    assert tareas["HITO"].nivel == 1
    assert tareas["P01-HOR"].nombre == "Hormigon muros"


def test_calendario_con_fin_de_semana_y_media_noche():
    spec = CalendarSpec(id="turnos", name="Turnos", weekly_windows={
        0: [WorkWindow(start_hour=0, end_hour=8), WorkWindow(start_hour=16, end_hour=24)],
        5: [WorkWindow(start_hour=8, end_hour=13)]})
    xml = exportar(_proyecto(spec), _programa()).decode("utf-8")
    assert "<ToTime>00:00:00</ToTime>" in xml  # media noche como la escribe MS Project
    assert leer(xml).calendarios[0].spec().weekly_windows == spec.weekly_windows


def test_xml_con_espacio_de_nombres_y_campos_personalizados():
    xml = exportar(_proyecto(), _programa()).decode("utf-8")
    assert xml.startswith("<?xml") and f'<Project xmlns="{NS}">' in xml
    assert f"<FieldID>{CAMPO_ID}</FieldID>" in xml and "<Alias>ID ConstructIQ</Alias>" in xml


def test_tareas_cambiadas_llevan_cambio_motivo_y_linea_base():
    proyecto, anterior = _proyecto(), _programa()
    nuevo = _programa(version=2, desfase_h=48, modo="CONV")
    lista = cambios(proyecto, nuevo, anterior)
    assert {c.actividad_id for c in lista} == {"P01-HOR", "P01-FRA", "P01-MOL", "HITO"}
    hor = next(c for c in lista if c.actividad_id == "P01-HOR")
    assert hor.dias == 2 and (hor.modo_antes, hor.modo_nuevo) == ("ACEL", "CONV")
    assert hor.texto() == "Inicio +2 d (03-03 → 05-03), modo ACEL → CONV"
    corto = cambios(proyecto, _programa(version=2, desfase_h=3), anterior)[0]
    assert corto.texto() == "Inicio +3 h (03-03 08:00 → 03-03 11:00)"

    plan = leer(exportar(proyecto, nuevo, anterior, motivo="HO-P1 llega 2 días tarde"))
    tareas = plan.actividades()
    assert tareas["P01-HOR"].cambio == hor.texto()
    assert tareas["P01-HOR"].notas.endswith("Motivo: HO-P1 llega 2 días tarde")
    assert tareas["P01-HOR"].linea_base == (h(48), h(56))
    assert tareas["P01-ENF"].cambio is None and tareas["P01-ENF"].notas is None
    assert "versión 2" in plan.nombre


def test_mspdi_lee_el_xml_exportado():
    """Lectura independiente con mspdi (opcional, no está en requirements.txt: pip install mspdi)."""
    mspdi = pytest.importorskip("mspdi")
    proyecto, anterior = _proyecto(), _programa()
    nuevo = _programa(version=2, desfase_h=48, modo="CONV")
    xml = exportar(proyecto, nuevo, anterior, motivo="HO-P1 llega 2 días tarde")
    assert mspdi.is_mspdi(xml)
    plan = mspdi.parse(xml)

    # El lector de mspdi ignora el orden, pero MS Project descarta sin avisar un elemento fuera de
    # lugar. Los elementos de cada tarea siguen el orden que mspdi midió en exportes reales.
    import xml.etree.ElementTree as ET
    from mspdi.writer import TASK_ORDER
    for tarea in ET.fromstring(xml).iter(f"{{{NS}}}Task"):
        etiquetas = [e.tag.split("}")[1] for e in tarea]
        comunes = [e for e in etiquetas if e in TASK_ORDER]
        assert comunes == sorted(comunes, key=TASK_ORDER.index), etiquetas
        if "ConstraintDate" in etiquetas:
            assert etiquetas.index("CalendarUID") < etiquetas.index("ConstraintDate")

    assert (plan.start, plan.finish, plan.calendar_uid) == (INICIO, h(90 + 48), 1)
    assert (plan.minutes_per_day, plan.minutes_per_week) == (480, 2400)
    calendario = plan.calendar()
    assert calendario.working_weekdays() == frozenset(range(5))
    assert all(calendario.week[d].times == [("08:00:00", "16:00:00")] for d in range(2, 7))
    assert not calendario.week[1].working and not calendario.week[7].working  # domingo y sábado

    # ID es la fila (1..N en el orden del archivo) y UID la identidad a la que apuntan los vínculos.
    assert [t.id for t in plan.tasks] == list(range(1, len(plan.tasks) + 1))
    resumen = [t for t in plan.tasks if t.summary]
    assert [(t.name, t.outline_level) for t in resumen] == [("Piso 1", 1)]
    hojas = {t.uid: t for t in plan.tasks if not t.summary}
    uid = {a.id: i for i, a in enumerate(proyecto.activities, start=1)}
    assert set(hojas) == set(uid.values())

    tramos = nuevo.by_id()
    for a in proyecto.activities:
        t, s = hojas[uid[a.id]], tramos[a.id]
        assert (t.start, t.finish) == (h(s.start_h), h(s.end_h)), a.id
        if a.status == ActivityStatus.PLANNED:
            # La fecha de la restricción sobrevive (va después de CalendarUID).
            assert (t.constraint_type, t.constraint_date) == (mspdi.SNET, h(s.start_h)), a.id
        else:
            assert t.constraint_type == mspdi.ASAP and t.percent_complete == 100
    assert hojas[uid["P01-HOR"]].duration_minutes == 8 * 60
    assert hojas[uid["P01-FRA"]].duration_format in mspdi.ELAPSED_DURATION_FORMATS
    assert hojas[uid["HITO"]].milestone
    assert "Motivo: HO-P1 llega 2 días tarde" in hojas[uid["P01-HOR"]].notes

    # Vínculos: guardados en la sucesora, desfase en minutos (el del modo elegido: CONV, 24 h).
    vinculos = {(l.pred_uid, t.uid): (l.type, l.lag_minutes) for t in hojas.values() for l in t.links}
    assert vinculos == {
        (uid["P01-ENF"], uid["P01-HOR"]): ("FS", 0),
        (uid["P01-HOR"], uid["P01-FRA"]): ("FS", 24 * 60),
        (uid["P01-HOR"], uid["P01-MOL"]): ("SS", 8 * 60),
        (uid["P01-FRA"], uid["HITO"]): ("FF", 0),
    }


def test_programa_incompleto_no_se_exporta():
    programa = _programa()
    programa.activities.pop()
    with pytest.raises(ValueError, match="no trae 1 actividades"):
        exportar(_proyecto(), programa)


# ---------------------------------------------------------------------- demo
@pytest.fixture
def sesion():
    return nueva_sesion(**RAPIDO)


@pytest.fixture
def cliente(sesion):
    app = FastAPI()
    app.include_router(crear_router(lambda: sesion))
    app.include_router(crear_router_msproject(lambda: sesion))
    return TestClient(app)


def test_la_app_de_demo_expone_la_descarga():
    demo = TestClient(crear_app_demo(**RAPIDO))
    r = demo.get("/terreno/plan.xml", params=dict(remitente="jefe_obra", version=1))
    assert r.status_code == 200 and leer(r.content).actividades()
    assert demo.get("/terreno/plan/cambios", params=dict(remitente="jefe_obra")).status_code == 200


def test_descarga_del_programa_vigente_antes_de_aprobar(sesion, cliente):
    r = cliente.get("/terreno/plan.xml", params=dict(remitente="jefe_obra"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml")
    assert 'filename="constructiq-caso_base-v1.xml"' in r.headers["content-disposition"]
    motor = sesion.motor
    proyecto, programa = motor.ws.project, motor.ws.approved
    plan = leer(r.content)
    tareas = plan.actividades()
    assert set(tareas) == {a.id for a in proyecto.activities}
    for s in programa.activities:
        assert (tareas[s.activity_id].inicio, tareas[s.activity_id].fin) == (
            proyecto.start + timedelta(hours=s.start_h), proyecto.start + timedelta(hours=s.end_h))
    assert sum(len(t.predecesoras) for t in tareas.values()) == len(proyecto.precedences)
    assert plan.calendarios[0].spec().weekly_windows == proyecto.calendar.weekly_windows
    assert all(t.cambio is None and t.linea_base is None for t in tareas.values())
    sin = cliente.get("/terreno/plan/cambios", params=dict(remitente="jefe_obra")).json()
    assert sin["version"] == 1 and sin["cambios"] == [] and sin["aprobado_por"] is None


def test_solo_remitentes_autorizados_descargan(cliente):
    assert cliente.get("/terreno/plan.xml", params=dict(remitente="intruso")).status_code == 403
    assert cliente.get("/terreno/plan.xml").status_code == 422


def test_descarga_despues_de_aprobar_con_cambios_y_motivo(sesion, cliente):
    texto = "El hormigón del piso 2 viene atrasado 20 días"  # atraso con impacto: siempre hay propuesta
    chat = cliente.post("/terreno/mensaje", json=dict(mensaje_id="WA-0001", remitente="jefe_obra",
                                                      texto=texto)).json()
    assert chat["estado"] == "propuesta"
    opcion = chat["alternativas"][0]
    a = cliente.post("/terreno/aprobar", json=dict(propuesta_id=chat["propuesta_id"],
                                                   alternativa_id=opcion["alternativa_id"],
                                                   remitente="jefe_obra")).json()
    assert a["version"] == 2

    r = cliente.get("/terreno/plan.xml", params=dict(remitente="jefe_obra", version=2))
    assert r.status_code == 200 and "v2.xml" in r.headers["content-disposition"]
    motor = sesion.motor
    proyecto, programa = motor.ws.project, motor.ws.approved
    anterior = motor.proposals[chat["propuesta_id"]].original_schedule
    tareas = leer(r.content).actividades()
    for s in programa.activities:
        assert tareas[s.activity_id].inicio == proyecto.start + timedelta(hours=s.start_h)
    # Línea base = programa que reemplazó la aprobación; las tareas movidas lo dicen en Texto3.
    previo = anterior.by_id()
    for aid, t in tareas.items():
        assert t.linea_base == (proyecto.start + timedelta(hours=previo[aid].start_h),
                                proyecto.start + timedelta(hours=previo[aid].end_h))
    lista = cliente.get("/terreno/plan/cambios", params=dict(remitente="jefe_obra")).json()
    assert lista["version"] == 2 and lista["aprobado_por"] == "Jefe de obra (demo)"
    assert lista["propuesta_id"] == chat["propuesta_id"] and lista["alternativa"] == opcion["nombre"]
    assert f"«{texto}»" in lista["motivo"] and "WA-0001" in lista["motivo"]
    movidas = {c["actividad_id"] for c in lista["cambios"]}
    assert movidas == {aid for aid, t in tareas.items() if t.cambio}
    assert movidas == {s.activity_id for s in programa.activities
                       if (s.start_h, s.end_h, s.mode_id) != (previo[s.activity_id].start_h,
                                                              previo[s.activity_id].end_h,
                                                              previo[s.activity_id].mode_id)}
    if movidas:
        aid = next(iter(movidas))
        assert texto in tareas[aid].notas

    # Un enlace de una versión anterior ya no descarga otro programa sin avisar.
    vieja = cliente.get("/terreno/plan.xml", params=dict(remitente="jefe_obra", version=1))
    assert vieja.status_code == 409 and "versión 2" in vieja.json()["detail"]


def test_chat_ofrece_la_descarga_despues_de_aprobar():
    html = Path(__file__).with_name("chat.html").read_text(encoding="utf-8")
    assert "/terreno/plan.xml?remitente=" in html and "&version=${r.version}" in html
