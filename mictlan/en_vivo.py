"""Consulta un solo viaje en la agencia, en el momento. No guarda nada."""
import queue
import threading
from urllib.parse import urlsplit

from .pipeline import Contexto, procesar_item
from .scraper_core import cargar_config


def crear_contexto():
    cfg = cargar_config()
    cfg["proxies"]["habilitado"] = False          # una sola consulta: conexion directa
    cfg["debug"].update(activo=False, guardar_html=False)
    return Contexto(cfg)


def fuente_de(ctx, agencia, url):
    """Nombre de la fuente, solo si la URL pertenece al sitio de esa agencia."""
    destino = urlsplit(str(url))
    for nombre, f in ctx.cfg["fuentes"].items():
        if f["agencia"] == agencia and destino.scheme == "https" and destino.netloc == urlsplit(f["url"]).netloc:
            return nombre
    return None


def consultar(ctx, agencia, url):
    """Fila recien extraida (columnas del Excel) o None si la agencia no respondio."""
    nombre = fuente_de(ctx, agencia, url)
    if not nombre:
        return None
    ctx.cache.clear()                             # tipo de cambio tambien al momento
    return procesar_item(ctx, nombre, url)


def consultar_varios(ctx, viajes):
    """viajes: [(clave, agencia, url)]. Entrega (clave, fila o None) conforme van llegando.

    Un hilo por agencia: avanzan a la vez y cada una conserva su espera entre peticiones.
    """
    por_agencia = {}
    for clave, agencia, url in viajes:
        por_agencia.setdefault(agencia, []).append((clave, url))
    salida, detener = queue.Queue(), threading.Event()
    ctx.cache.clear()

    def trabajar(agencia, lista):
        for clave, url in lista:
            if detener.is_set():
                return
            try:
                nombre = fuente_de(ctx, agencia, url)
                fila = procesar_item(ctx, nombre, url) if nombre else None
            except Exception:                        # un viaje que falla no detiene a los demas
                fila = None
            salida.put((clave, fila))

    for agencia, lista in por_agencia.items():
        threading.Thread(target=trabajar, args=(agencia, lista), daemon=True).start()
    try:
        for _ in viajes:
            yield salida.get()
    finally:
        detener.set()                                # si se interrumpe, no se siguen pidiendo paginas
