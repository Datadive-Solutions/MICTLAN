"""Convierte las filas del Excel en las tablas de la web (viajes, viaje_paises, precios)."""
from datetime import datetime

from .esquema import a_fecha

# Grafias distintas del mismo pais vistas en las fuentes.
ALIAS_PAIS = {
    "Hungria": "Hungría", "Japon": "Japón", "Paises Bajos": "Países Bajos", "Holanda": "Países Bajos",
    "Letonia (Latvia)": "Letonia", "Macedonia": "Macedonia del Norte", "Tunez": "Túnez",
}

VIAJE = {
    "agencia": "Agencia", "codigo": "Código del viaje", "nombre": "Nombre del viaje", "url": "URL",
    "dias": "Días", "noches": "Noches", "ciudades": "Ciudades", "vuelo_internacional": "Vuelo internacional",
    "aerolinea": "Aerolínea", "hoteles": "Hoteles", "incluye": "Incluye", "no_incluye": "No incluye",
    "itinerario": "Itinerario",
}


def paises(texto):
    partes = (p.strip() for p in str(texto or "").split(","))
    return list(dict.fromkeys(ALIAS_PAIS.get(p, p) for p in partes if p))


def _iso(valor):
    fecha = a_fecha(valor) if valor else ""
    return fecha.isoformat() if fecha else None


def _momento(valor):
    """Fecha y hora de la consulta; las extracciones programadas quedan a las 00:00."""
    if isinstance(valor, datetime):
        return valor.replace(microsecond=0).isoformat()
    fecha = _iso(valor)
    return f"{fecha}T00:00:00" if fecha else None


def _valor(v):
    return None if v in ("", None) else v


def convertir(filas):
    """(viajes, paises_por_clave, precios). Clave = (agencia, codigo).

    precios es una lista de (clave, registro) con TODAS las consultas; viaje y paises salen de la mas reciente.
    Se omiten las filas sin clave, fecha, precio o moneda."""
    viajes, por_pais, precios = {}, {}, {}
    for f in filas:
        clave = (f.get("Agencia"), str(f.get("Código del viaje") or f.get("URL") or ""))
        momento, precio, moneda = _momento(f.get("Fecha de consulta")), _valor(f.get("Precio desde")), f.get("Moneda")
        if not all((*clave, momento, precio, moneda)):
            continue
        precios[clave, momento] = {
            "fecha_consulta": momento, "precio": precio, "impuestos": _valor(f.get("Impuestos")),
            "moneda": moneda, "tipo_cambio": _valor(f.get("Tipo de cambio usado")),
            "base_ocupacion": _valor(f.get("Base de ocupación")),
            "fechas_salida": _valor(f.get("Fechas de salida")), "vigencia": _iso(f.get("Vigencia")),
        }
        if clave not in viajes or momento[:10] >= viajes[clave]["actualizado"]:
            viaje = {col: _valor(f.get(origen)) for col, origen in VIAJE.items()}
            viaje.update(codigo=clave[1], actualizado=momento[:10])
            viajes[clave] = viaje
            por_pais[clave] = paises(f.get("Países"))
    return list(viajes.values()), por_pais, [(clave, registro) for (clave, _), registro in precios.items()]
