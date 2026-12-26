"""Guarda lo extraido desde la app: en el Excel (modo demo) o en Supabase."""
from .almacenamiento import AlmacenExcel
from .scraper_core import cargar_config


def guardar_excel(filas, cfg=None):
    """Anade las filas como registros nuevos (con respaldo previo). False si no se pudo escribir el archivo."""
    if not filas:
        return True
    almacen = AlmacenExcel(cfg or cargar_config()["almacenamiento"])
    antes = almacen.ruta.stat().st_mtime_ns if almacen.ruta.exists() else None
    almacen.upsert(filas)
    return almacen.ruta.stat().st_mtime_ns != antes          # abierto en Excel: queda como _PENDIENTE


def guardar_supabase(tablas, viaje_id, viaje, precio):
    """La base fija la fecha y solo admite registrar precios de viajes que ya existen."""
    datos = {**viaje, **precio}
    tablas.rpc("guardar_consulta", {
        "p_viaje": int(viaje_id), "p_precio": precio["precio"], "p_moneda": precio["moneda"],
        "p_impuestos": precio["impuestos"], "p_tipo_cambio": precio["tipo_cambio"],
        "p_base": precio["base_ocupacion"], "p_fechas": datos["fechas_salida"], "p_vigencia": datos["vigencia"]})
