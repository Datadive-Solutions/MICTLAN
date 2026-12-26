"""Sin red: respuestas reales guardadas el 2026-12-23. Valores verificados contra cada pagina."""
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from mictlan.esquema import normalizar_fila
from mictlan.extractores import extraer_detalle, hoteles_de_tabla, vuelo_internacional

FIX = Path(__file__).parent / "fixtures_html"


def leer(nombre):
    return (FIX / nombre).read_text(encoding="utf-8")


def fila(fuente, url, obtener):
    return normalizar_fila(extraer_detalle(fuente, url, obtener))


def test_megatravel():
    f = fila("megatravel", "u", lambda u: leer("megatravel_30282.html"))
    assert (f["Código del viaje"], f["Días"], f["Noches"]) == ("MT-30282", 17, 13)
    assert (f["Precio desde"], f["Impuestos"], f["Tipo de cambio usado"]) == (2699, 999, 19.99)
    assert f["Base de ocupación"] == "doble" and f["Vuelo internacional"] == "sí"
    assert "DÍA 17" in f["Itinerario"]                        # el HTML visible corta en el dia 4
    assert f["Fechas de salida"].startswith("31/05/2027, 28/06/2027, 14/07/2027")


def test_consolid():
    f = fila("consolid", "u", lambda u: leer("consolid_JT-20011.html"))
    assert (f["Código del viaje"], f["Precio desde"], f["Días"]) == ("CNS-JT-20011", 1698, 9)
    assert f["Base de ocupación"] == "doble" and f["Vuelo internacional"] == "no"
    assert "Hua Hin: Radisson Hua Hin / U Hua Hin" in f["Hoteles"]     # fila con celda combinada
    assert f["Impuestos"] == "" and f["Aerolínea"] == ""               # no publicado: vacio


def test_consolid_sin_incluye():
    f = fila("consolid", "u", lambda u: leer("consolid_MT-20026.html"))
    assert f["Incluye"] == "" and f["Vuelo internacional"] == "no especificado"
    assert f["Itinerario"] and "Yanjing Hotel Beijing" in f["Hoteles"]


def test_petra():
    f = fila("petra", "https://www.petra.mx/cto.shtml?cid=1978",
             lambda u: leer(f"petra_{u.rstrip('/').split('/api/')[1].split('/')[0]}"
                            + ("_1978.json" if "Circuito" in u else ".json")))
    assert (f["Nombre del viaje"], f["Días"], f["Precio desde"]) == ("TAILANDIA ESENCIAL", 7, 1045)
    assert f["Tipo de cambio usado"] == 20.33 and f["Vuelo internacional"] == "no"
    assert f["Fechas de salida"].startswith("07/04/2027") and f["Hoteles"] == ""


def test_vuelo_no_se_supone():
    assert vuelo_internacional("Vuelos en clase económica del itinerario", "") == "no especificado"
    assert vuelo_internacional("", "Impuestos de boleto de avión México") == "no especificado"
    assert hoteles_de_tabla("") == []


def test_petra_salidas_diarias_en_formato_local():
    respuestas = {"Detalle": "{}", "Precios": '{"Activado": 1}', "Dias":
                  '{"SalidasDiarias": 1, "SalidasDiariasDatos": [{"FechaIn": "2026-04-07", "FechaOut": "2027-03-30"}]}'}
    respuestas["Detalle"] = '{"TituloFix": "X"}'
    f = fila("petra", "https://www.petra.mx/cto.shtml?cid=1",
             lambda u: next(v for k, v in respuestas.items() if k in u.split("/api/Circuito")[1]))
    assert f["Fechas de salida"] == "Diarias del 07/04/2026 al 30/03/2027"
