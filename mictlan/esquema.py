"""Columnas de la hoja Base (mismo orden que la plantilla), tipos y validacion."""
import re
from datetime import date, datetime

COLUMNAS = [
    "Agencia", "Código del viaje", "Nombre del viaje", "URL", "Fecha de consulta", "Días",
    "Noches", "Países", "Ciudades", "Precio desde", "Moneda", "Impuestos",
    "Precio total en MXN", "Tipo de cambio usado", "Base de ocupación", "Vuelo internacional",
    "Aerolínea", "Hoteles", "Incluye", "No incluye", "Itinerario", "Fechas de salida", "Vigencia",
]
CALCULADAS = {"Precio total en MXN"}          # formula de Excel, no se extrae
CRITICOS = ["Agencia", "Nombre del viaje", "URL", "Días", "Precio desde", "Moneda", "Itinerario"]


def a_texto(v):
    """Colapsa espacios pero conserva los saltos de linea (Incluye, Itinerario)."""
    lineas = (re.sub(r"[^\S\n]+", " ", x).strip() for x in str(v).split("\n"))
    return "\n".join(x for x in lineas if x)[:32767]          # limite de una celda


def a_lista(v):
    if isinstance(v, (list, tuple)):
        v = ", ".join(dict.fromkeys(a_texto(x) for x in v if a_texto(x)))
    return a_texto(v)


def a_entero(v):
    m = re.search(r"\d+", str(v))
    return int(m.group(0)) if m else ""


def a_decimal(v):
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^\d,.\-]", "", str(v)).strip(".,")
    if re.search(r",\d{1,2}$", s) and s.count(",") == 1:      # 1234,50 o 1.234,50
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return ""


def a_fecha(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    for formato in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(v).strip(), formato).date()
        except ValueError:
            continue
    return ""


def a_categoria(opciones):
    def normalizar(v):
        s = a_texto(v).lower()
        s = {"mxp": "mxn"}.get(s, s)                # Petra escribe MXP
        return next((o for o in opciones if o.lower() == s), "")
    return normalizar


TIPOS = {
    "Fecha de consulta": a_fecha, "Vigencia": a_fecha,
    "Días": a_entero, "Noches": a_entero,
    "Precio desde": a_decimal, "Impuestos": a_decimal, "Tipo de cambio usado": a_decimal,
    "Aerolínea": a_lista, "Países": a_lista, "Ciudades": a_lista, "Hoteles": a_lista, "Fechas de salida": a_lista,
    "Moneda": a_categoria(["MXN", "USD"]),
    "Base de ocupación": a_categoria(["doble", "triple", "cuádruple", "sencilla", "no especificado"]),
    "Vuelo internacional": a_categoria(["sí", "no", "no especificado"]),
}


def fila_vacia():
    return {c: "" for c in COLUMNAS}


def normalizar_fila(fila):
    out = fila_vacia()
    for c in COLUMNAS:
        v = fila.get(c, "")
        if v not in ("", None):
            out[c] = TIPOS.get(c, a_texto)(v)
    if not out["Fecha de consulta"]:
        out["Fecha de consulta"] = date.today()
    if out["Países"] == "México":                   # viaje interno: un vuelo incluido no es internacional
        out["Vuelo internacional"] = "no"
    return out


def validar_fila(fila):
    errores = []
    if not fila.get("Agencia"):
        errores.append("Agencia vacia")
    if not (fila.get("Código del viaje") or fila.get("URL")):
        errores.append("sin Código ni URL (no hay clave)")
    for c in ("Precio desde", "Impuestos"):
        if fila.get(c) not in ("", None) and fila[c] < 0:
            errores.append(f"{c} negativo")
    return errores


def fila_incompleta(fila):
    return any(fila.get(c) in ("", None) for c in CRITICOS)
