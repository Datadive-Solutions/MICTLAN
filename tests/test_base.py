"""Tests sin red. Los de extractores se agregan con HTML real en tests/fixtures_html/."""
import shutil
import sys
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from mictlan.almacenamiento import AlmacenExcel
from mictlan.esquema import a_decimal, normalizar_fila
from mictlan.extractores import extraer_links, links_desde_api, url_de_pagina
from mictlan.extractores import base_de_tabla, hoteles_de_tabla
from mictlan.pipeline import semillas
from mictlan.scraper_core import ProxyPool, UserAgentPool, permitido, reglas_robots


def almacen(tmp_path):
    shutil.copy(RAIZ / "plantillas/Base itinerarios.xlsx", tmp_path / "plantilla.xlsx")
    return AlmacenExcel({
        "plantilla": str(tmp_path / "plantilla.xlsx"), "directorio": str(tmp_path / "out"),
        "archivo": "t.xlsx", "hoja": "Base", "backup_antes_de_actualizar": True,
        "directorio_backups": str(tmp_path / "bk"), "max_backups": 5,
        "formula_total_mxn": "=J{f}*N{f}",
    })


def fila(**extra):
    return normalizar_fila({"Agencia": "A", "URL": "https://x.test/1", **extra})


def test_vacio_no_es_cero():
    f = fila()
    assert f["Precio desde"] == "" and f["Días"] == ""
    assert f["Fecha de consulta"] == date.today()


def test_decimales():
    assert a_decimal("$1,234.50 USD") == 1234.5
    assert a_decimal("1.234,50") == 1234.5
    assert a_decimal("desde 2,999") == 2999.0
    assert a_decimal("consultar") == ""


def test_upsert_no_duplica_y_conserva_plantilla(tmp_path):
    a = almacen(tmp_path)
    a.upsert([fila(**{"Precio desde": "100"})])
    res = a.upsert([fila(**{"Precio desde": "120", "Código del viaje": "C1"})])
    assert res == {"insertadas": 0, "actualizadas": 1}
    a.upsert([fila(**{"Precio desde": ""})])                      # vacio no borra
    a.upsert([fila(**{"Precio desde": "999"})], modo="rellenar")  # rellenar no pisa
    assert [f["Precio desde"] for f in a.leer()] == [120]
    wb = load_workbook(a.ruta)
    assert "Diccionario" in wb.sheetnames
    assert wb["Base"]["M2"].value == "=J2*N2"


def test_cada_fecha_de_consulta_es_un_registro_nuevo(tmp_path):
    a = almacen(tmp_path)
    a.upsert([fila(**{"Precio desde": "100", "Impuestos": "9", "Hoteles": "H", "Fecha de consulta": "2027-01-01"})])
    a.upsert([fila(**{"Precio desde": "120", "Fecha de consulta": "2027-01-16"})])
    viejo, nuevo = a.leer()
    assert (viejo["Precio desde"], nuevo["Precio desde"]) == (100, 120)
    assert nuevo["Hoteles"] == "H" and nuevo["Impuestos"] is None          # el precio no se arrastra


def test_texto_web_no_es_formula(tmp_path):
    a = almacen(tmp_path)
    a.upsert([fila(**{"Nombre del viaje": "=1+1"})])
    assert load_workbook(a.ruta)["Base"]["C2"].data_type == "s"


def test_links_y_paginas():
    html = '<div id="c"><a href="/v/1">a</a><a href="/v/1#x">b</a><a href="#">c</a></div><a href="/no">d</a>'
    assert extraer_links(html, "https://x.test/l", "#c a") == ["https://x.test/v/1"]
    assert extraer_links(html, "https://x.test/l", None) == []
    assert url_de_pagina("https://x.test/l", "page", 2) == "https://x.test/l?page=2"
    assert url_de_pagina("https://x.test/l?r=9", "page", 2) == "https://x.test/l?r=9&page=2"


def test_robots_con_comodin():
    reglas = reglas_robots("User-Agent: *\nAllow: /\nDisallow: /*?\n")
    assert permitido(reglas, "/viajes-asia")
    assert not permitido(reglas, "/viajes-asia?page=2")


def test_links_desde_api():
    texto = '[{"Circuito_Id": 7}, {"Circuito_Id": 7}, {"Circuito_Id": null}, {"Circuito_Id": 8}]'
    assert links_desde_api(texto, "Circuito_Id", "u?cid={id}") == ["u?cid=7", "u?cid=8"]


def test_semillas_resuelve_destinos():
    fuente = {"url": "https://x.mx/l?r={destino}", "destinos": {"asia": 9, "europa": 6},
              "paginacion": {"tipo": "api_json", "url_api": "https://x.mx/api/{destino}"}}
    todas = dict(semillas(fuente))
    assert todas["europa"]["url"].endswith("r=6")
    assert todas["asia"]["paginacion"]["url_api"].endswith("/9")
    assert list(dict(semillas(fuente, "asia"))) == ["asia"]


def test_proxies_se_pausan_tras_fallos_seguidos():
    pool = ProxyPool({"fallos_para_pausar": 2, "refresco_minutos": 15}, UserAgentPool())
    pool.resultado(False)
    pool.resultado(True)
    pool.resultado(False)
    assert not pool.pausado()
    pool.resultado(False)
    assert pool.pausado()


def test_moneda_mxp_es_mxn():
    assert normalizar_fila({"Moneda": "MXP"})["Moneda"] == "MXN"


def test_viaje_solo_mexico_no_tiene_vuelo_internacional():
    assert normalizar_fila({"Países": ["México"], "Vuelo internacional": "sí"})["Vuelo internacional"] == "no"
    assert normalizar_fila({"Países": ["Japón"], "Vuelo internacional": "sí"})["Vuelo internacional"] == "sí"


def test_tabla_de_hoteles_sin_columna_hotel():
    html = ("<table><tr><td>HOTELES PREVISTOS</td></tr><tr><td>HOTELES VERSIÓN CLÁSICA</td><td>CIUDAD</td></tr>"
            "<tr><td>Hotel Uno</td><td>Creel</td></tr></table>")
    assert hoteles_de_tabla(html) == ["Creel: Hotel Uno"]


def test_base_cuadruple_desde_tabla_de_tarifas():
    html = ("<table><tr><td>CUÁDRUPLE</td><td>TRIPLE</td><td>DOBLE</td></tr>"
            "<tr><td>$ 18,999</td><td>$ 19,499</td><td>$ 20,299</td></tr></table>")
    assert base_de_tabla(html, 18999) == "cuádruple"
    assert normalizar_fila({"Base de ocupación": "cuádruple"})["Base de ocupación"] == "cuádruple"


def test_base_etiqueta_a_la_izquierda_y_precio_con_espacio():
    assert base_de_tabla("<table><tr><td>Doble</td><td>$ 1599</td></tr></table>", 1599) == "doble"
    assert base_de_tabla("<table><tr><td>TRIPLE</td></tr><tr><td>$3, 099</td></tr></table>", 3099) == "triple"
    assert base_de_tabla("<table><tr><td>Menor</td><td>$ 899</td></tr></table>", 899) == "no especificado"
