"""Pruebas sin red de la carga y la app web."""
import shutil
import sys
from datetime import datetime
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "app"))

import analisis
from mictlan import en_vivo, guardar
from mictlan.continentes import CONTINENTE
from mictlan.scraper_core import cargar_config
from mictlan.cargar import cargar, leer_excel
from mictlan.tablas import convertir, paises

APP = str(RAIZ / "app" / "streamlit_app.py")


@pytest.fixture(autouse=True)
def excel_protegido(monkeypatch):
    """Ninguna prueba de la app escribe en el Excel real: se anotan las filas que se habrian guardado."""
    guardadas = []
    monkeypatch.setattr(guardar, "guardar_excel", lambda filas: guardadas.extend(filas) or True)
    return guardadas


def fila(codigo, agencia="A", precio=100.0, tc=20.0, fecha=datetime(2027, 1, 1), imp="", moneda="USD"):
    return {"Agencia": agencia, "Código del viaje": codigo, "Nombre del viaje": codigo, "URL": f"https://x/{codigo}",
            "Fecha de consulta": fecha, "Precio desde": precio, "Moneda": moneda, "Impuestos": imp,
            "Tipo de cambio usado": tc, "Países": "Japon, Japón, Hungria", "Días": 10, "Base de ocupación": "doble"}


class TablasFalsas:
    def __init__(self):
        self.datos = {}

    def upsert(self, tabla, filas, conflicto, devolver=False, ignorar=False):
        self.datos[tabla] = filas
        return [{**f, "id": i} for i, f in enumerate(filas, 1)] if devolver else []

    def borrar(self, tabla, filtro):
        pass


def test_paises_unifica_grafias():
    assert paises("Japon, Japón, Holanda, Hungria") == ["Japón", "Países Bajos", "Hungría"]


def test_cargar_omite_filas_sin_precio():
    t = TablasFalsas()
    assert cargar(t, [fila("1"), fila("2", precio="")]) == (1, 1)
    assert t.datos["precios"][0]["fecha_consulta"] == "2027-01-01T00:00:00"
    assert t.datos["precios"][0]["impuestos"] is None
    assert [p["pais"] for p in t.datos["viaje_paises"]] == ["Japón", "Hungría"]


def test_conserva_todos_los_registros_y_muestra_el_reciente():
    filas = []
    for dia, precio in [(1, 100.0), (2, 110.0), (16, 121.0)]:      # 1 y 2 son la misma quincena
        filas += [fila("1", precio=precio, fecha=datetime(2027, 1, dia), imp=10.0),
                  fila("2", agencia="B", tc="", fecha=datetime(2027, 1, dia))]
    todos = [convertir([f]) for f in filas]
    ids = {("A", "1"): 1, ("B", "2"): 2}
    df = analisis.preparar(
        [{"id": ids[k], "agencia": k[0], "nombre": k[1]} for k in ids],
        [{"viaje_id": i, "pais": "Japón"} for i in ids.values()],
        [{"viaje_id": ids[k], **p} for _, _, pr in todos for k, p in pr])
    assert len(df) == 6                                              # nada se descarta
    a = df[df["viaje_id"] == 1].sort_values("periodo")
    assert a["total_mxn"].tolist() == [2200.0, 2400.0, 2620.0]
    assert analisis.vigentes(df).set_index("viaje_id").loc[1, "total_mxn"] == 2620.0
    assert analisis.por_quincena(df[df["viaje_id"] == 1])["total_mxn"].tolist() == [2400.0, 2620.0]
    b = df[df["viaje_id"] == 2].iloc[0]
    assert b["tc"] == 20.0 and "estimado" in b["avisos"]
    assert analisis.variaciones(df).set_index("viaje_id").loc[1, "cambio_pct"] == 9.2


def test_sin_secretos_ni_demo_no_muestra_datos(monkeypatch):
    monkeypatch.delenv("MICTLAN_DEMO", raising=False)
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception and at.error and not at.dataframe


def test_con_secretos_pide_sesion(monkeypatch):
    monkeypatch.delenv("MICTLAN_DEMO", raising=False)
    at = AppTest.from_file(APP, default_timeout=60)
    at.secrets["SUPABASE_URL"] = "https://x.supabase.co"
    at.secrets["SUPABASE_ANON_KEY"] = "k"
    at.run()
    assert not at.exception and len(at.text_input) == 2 and not at.dataframe


def test_demo_compara_un_destino(monkeypatch):
    if not (RAIZ / "datos/salida/base_itinerarios.xlsx").exists():
        pytest.skip("sin Excel local")
    monkeypatch.setenv("MICTLAN_DEMO", "1")
    at = AppTest.from_file(APP, default_timeout=120).run()
    at.sidebar.selectbox[0].set_value("Japón").run()
    assert not at.exception and at.dataframe and len(at.dataframe[0].value) > 0


def test_en_vivo_solo_consulta_el_sitio_de_la_agencia():
    ctx = en_vivo.crear_contexto()
    assert en_vivo.fuente_de(ctx, "Petra", "https://www.petra.mx/cto.shtml?cid=1") == "petra"
    assert en_vivo.fuente_de(ctx, "Petra", "https://otro.example/cto.shtml?cid=1") is None
    assert en_vivo.fuente_de(ctx, "Petra", "http://www.petra.mx/cto.shtml?cid=1") is None


def test_contraste_marca_cambios_y_fechas():
    guardado = {"precio": 100.0, "moneda": "USD", "impuestos": float("nan"), "tc": 20.0, "total_mxn": 2000.0,
                "base_ocupacion": "doble", "vigencia": "2027-01-01", "fechas_salida": "01/02/2027, 08/02/2027"}
    tabla, nuevas, retiradas = analisis.contraste(
        guardado, {"vigencia": "2027-01-01", "fechas_salida": "08/02/2027, 15/02/2027"},
        {"precio": 110.0, "moneda": "USD", "impuestos": None, "tipo_cambio": None, "base_ocupacion": "doble"})
    cambios = tabla.set_index("Dato")["Cambió"]
    assert cambios["Precio desde"] == "sí" and cambios["Total MXN"] == "sí" and cambios["Impuestos"] == "no"
    assert (nuevas, retiradas) == (["15/02/2027"], ["01/02/2027"])


def test_todo_pais_del_excel_tiene_continente():
    ruta = RAIZ / "datos/salida/base_itinerarios.xlsx"
    if not ruta.exists():
        pytest.skip("sin Excel local")
    _, por_pais, _ = convertir(leer_excel(ruta))
    assert not {p for ps in por_pais.values() for p in ps} - set(CONTINENTE)


def test_consultar_varios_no_se_detiene_por_un_fallo(monkeypatch):
    def falso(ctx, nombre, url):
        if url.endswith("2"):
            raise ValueError("pagina cambiada")
        return {"URL": url}

    monkeypatch.setattr(en_vivo, "procesar_item", falso)
    ctx = en_vivo.crear_contexto()
    pedidos = [(i, "Petra", f"https://www.petra.mx/cto.shtml?cid={i}") for i in (1, 2, 3)]
    salida = dict(en_vivo.consultar_varios(ctx, pedidos + [(4, "Petra", "https://otro.example/x")]))
    assert salida[1] and salida[3] and salida[2] is None and salida[4] is None


def test_extraer_varios_desde_la_app(monkeypatch, excel_protegido):
    if not (RAIZ / "datos/salida/base_itinerarios.xlsx").exists():
        pytest.skip("sin Excel local")
    monkeypatch.setenv("MICTLAN_DEMO", "1")

    def falso(ctx, viajes):
        for viaje_id, agencia, url in viajes:
            yield viaje_id, {"Agencia": agencia, "Código del viaje": str(viaje_id), "URL": url,
                             "Nombre del viaje": "x", "Fecha de consulta": datetime(2027, 1, 1),
                             "Precio desde": 1.0, "Moneda": "USD", "Tipo de cambio usado": 20.0}

    monkeypatch.setattr(en_vivo, "consultar_varios", falso)
    at = AppTest.from_file(APP, default_timeout=120).run()
    at.sidebar.selectbox[0].set_value("Japón").run()
    assert at.button[0].disabled                                   # nada se pide sin elegir
    caja = next(s for s in at.main.selectbox if s.label.startswith("Contrastar"))
    opcion = next(o for o in caja.options if o.startswith("Resultados de la tabla"))
    caja.set_value("Resultados de la tabla: Japón").run()
    next(b for b in at.button if b.label == "Extraer ahora").click().run()
    assert not at.exception and opcion
    resultado = next(d.value for d in at.dataframe if "Total ahora" in d.value.columns)
    assert len(resultado) > 1 and set(resultado["Estado"]) == {"cambió"}
    assert len(excel_protegido) == len(resultado)                  # cada precio obtenido se guarda


GUARDAR_EXCEL_REAL = guardar.guardar_excel


def test_guardar_en_una_copia_del_excel(tmp_path):
    original = RAIZ / "datos/salida/base_itinerarios.xlsx"
    if not original.exists():
        pytest.skip("sin Excel local")
    shutil.copy2(original, tmp_path / "copia.xlsx")
    cfg = {**cargar_config()["almacenamiento"], "directorio": str(tmp_path), "archivo": "copia.xlsx",
           "directorio_backups": str(tmp_path / "bk")}
    filas = leer_excel(tmp_path / "copia.xlsx")
    nueva = {**filas[0], "Precio desde": 1234.0, "Fecha de consulta": datetime(2027, 1, 5).date()}
    del nueva["Precio total en MXN"]
    assert GUARDAR_EXCEL_REAL([nueva], cfg)
    despues = leer_excel(tmp_path / "copia.xlsx")
    assert len(despues) == len(filas) + 1                          # registro nuevo, el anterior intacto
    assert despues[0]["Precio desde"] == filas[0]["Precio desde"] and despues[-1]["Precio desde"] == 1234.0
    assert list((tmp_path / "bk").glob("*.xlsx"))


def test_guardar_en_supabase_llama_a_la_funcion():
    llamadas = []

    class Falsa:
        def rpc(self, funcion, datos):
            llamadas.append((funcion, datos))

    guardar.guardar_supabase(Falsa(), 7, {"fechas_salida": None, "vigencia": "2027-01-01"},
                             {"precio": 10.0, "moneda": "USD", "impuestos": None, "tipo_cambio": 20.0,
                              "base_ocupacion": "doble"})
    assert llamadas[0][0] == "guardar_consulta" and llamadas[0][1]["p_viaje"] == 7


def test_app_con_historial_muestra_el_registro_reciente(monkeypatch):
    import streamlit as st
    from mictlan import cargar as modulo
    base = [fila("1", precio=100.0), fila("1", precio=150.0, fecha=datetime(2027, 1, 3, 14, 30))]
    monkeypatch.setattr(modulo, "leer_excel", lambda ruta: base)
    monkeypatch.setenv("MICTLAN_DEMO", "1")
    st.cache_data.clear()
    at = AppTest.from_file(APP, default_timeout=120).run()
    at.sidebar.selectbox[0].set_value("Japón").run()
    st.cache_data.clear()                                          # no dejar datos falsos en la cache
    assert not at.exception
    tabla = at.dataframe[0].value
    assert len(tabla) == 1 and tabla.iloc[0]["Total MXN"] == 3000.0
    assert tabla.iloc[0]["Consultado"] == "03/01/2027 14:30" and tabla.iloc[0]["Registros"] == 2


def test_por_defecto_no_se_oculta_ninguna_agencia(monkeypatch):
    import streamlit as st
    from mictlan import cargar as modulo
    base = [fila("1"), {**fila("2", agencia="B"), "Base de ocupación": "cuádruple"}]
    monkeypatch.setattr(modulo, "leer_excel", lambda ruta: base)
    monkeypatch.setenv("MICTLAN_DEMO", "1")
    st.cache_data.clear()
    at = AppTest.from_file(APP, default_timeout=120).run()
    at.sidebar.selectbox[0].set_value("Japón").run()
    st.cache_data.clear()
    assert set(at.dataframe[0].value["Agencia"]) == {"A", "B"} and at.warning
