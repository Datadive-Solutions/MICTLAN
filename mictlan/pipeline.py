"""CLI del scraper.

  python -m mictlan acceso                 status code de cada URL semilla (no extrae)
  python -m mictlan links                  Fase 1: recorre paginas e imprime links encontrados
  python -m mictlan probar-url F URL       prueba el extractor de la fuente F, sin tocar el Excel
  python -m mictlan extraer                Fase 1 + Fase 2 de lo que aun no esta en el Excel
  python -m mictlan extraer --actualizar   vuelve a leer tambien lo ya capturado
  python -m mictlan enriquecer             re-visita las filas incompletas
  Todos aceptan --fuente NOMBRE y --destino NOMBRE.
"""
import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup

from . import extractores
from .almacenamiento import AlmacenExcel
from .esquema import COLUMNAS, fila_incompleta, normalizar_fila, validar_fila
from .scraper_core import (Debugger, HttpClient, ProxyPool, StatusMonitor, UserAgentPool,
                          cargar_config, configurar_logger, log)


class Contexto:
    def __init__(self, cfg):
        self.cfg = cfg
        uas = UserAgentPool(cfg["user_agents"]["modo"])
        self.monitor = StatusMonitor()
        self.proxies = ProxyPool(cfg["proxies"], uas) if cfg["proxies"]["habilitado"] else None
        self.http = HttpClient(cfg["red"], uas, self.monitor, self.proxies)
        self.dbg = Debugger(cfg["debug"])
        self.almacen = AlmacenExcel(cfg["almacenamiento"])
        self.cache = {}

    def pedir(self, fuente, url):
        """GET respetando robots.txt (si esta activado)."""
        if not self.http.robots_permite(url):
            if self.cfg["red"]["respetar_robots"]:
                log.warning(f"   [ROBOTS] prohibida, se omite: {url}")
                return None
            log.warning(f"   [ROBOTS] prohibida por robots.txt, se pide igual: {url}")
        return self.http.get(url, self.cfg["fuentes"][fuente].get("delay"))


def modo_acceso(ctx, fuentes, args):
    """Peticion directa a cada URL semilla; reporta el status aunque robots.txt la prohiba."""
    resultados = {}
    for nombre in fuentes:
        for destino, f in semillas(ctx.cfg["fuentes"][nombre], args.destino):
            etiqueta = f"{nombre}/{destino}"
            log.info(f"\n[{etiqueta}]")
            if not ctx.http.robots_permite(f["url"]):
                log.warning("   [ROBOTS] la URL semilla esta prohibida por robots.txt")
            html = ctx.http.get(f["url"], f.get("delay"))
            resultados[etiqueta] = bool(html)
            if html:
                soup = BeautifulSoup(html, "lxml")
                log.info(f"   titulo: {soup.title.get_text(strip=True) if soup.title else '(sin titulo)'}")
                log.info(f"   <a href> en el HTML: {len(soup.find_all('a', href=True))}")
                ruta = ctx.dbg.guardar_html(f["url"], html)
                if ruta:
                    log.info(f"   HTML guardado: {ruta.name}")
    log.info("\n" + "=" * 70)
    for nombre, ok in resultados.items():
        log.info(f"   {nombre:<28} {'OK (200)' if ok else 'FALLO'}")
    return 0 if all(resultados.values()) else 1


def semillas(f, destino=None):
    """[(destino, fuente con sus URL ya resueltas)] segun 'destinos' del config."""
    for clave, valor in f["destinos"].items():
        if destino and clave != destino:
            continue
        pag = dict(f["paginacion"])
        if "url_api" in pag:
            pag["url_api"] = pag["url_api"].format(destino=valor)
        yield clave, {**f, "url": f["url"].format(destino=valor), "paginacion": pag}


def recolectar_links(ctx, nombre, destino=None) -> list[str]:
    """Fase 1 de todos los destinos pedidos, sin links repetidos."""
    links = {}
    for clave, f in semillas(ctx.cfg["fuentes"][nombre], destino):
        links.update(dict.fromkeys(links_de_semilla(ctx, nombre, clave, f)))
    return list(links)


def links_de_semilla(ctx, nombre, destino, f) -> list[str]:
    """Imprime cada link nuevo por pagina."""
    pag = f["paginacion"]
    log.info(f"\n[FASE 1 {nombre}/{destino}] paginacion: {pag['tipo']}")
    if pag["tipo"] == "api_json":
        texto = ctx.pedir(nombre, pag["url_api"])
        links = extractores.links_desde_api(texto, pag["campo_id"], pag["plantilla_link"]) if texto else []
        for x in links:
            log.info(f"      {x}")
        return _cerrar_fase1(nombre, links)
    if not f.get("selector_links"):
        log.warning("   PENDIENTE: falta 'selector_links' en config.yaml")
        return []
    if pag["tipo"] not in ("parametro_url", "ninguna"):
        log.warning("   Paginacion aun no implementada: solo se lee la primera pagina")
    paginas = pag.get("max_paginas", 1) if pag["tipo"] == "parametro_url" else 1
    links = {}
    for n in range(1, paginas + 1):
        url = extractores.url_de_pagina(f["url"], pag.get("parametro"), n)
        html = ctx.pedir(nombre, url)
        if not html:
            break
        nuevos = [x for x in extractores.extraer_links(html, url, f["selector_links"]) if x not in links]
        log.info(f"   pagina {n}: {len(nuevos)} links nuevos")
        for x in nuevos:
            log.info(f"      {x}")
        if not nuevos:
            break
        links.update(dict.fromkeys(nuevos))
    return _cerrar_fase1(nombre, list(links))


def _cerrar_fase1(nombre, links):
    if links:
        log.info(f"   {nombre}: {len(links)} links")
    else:
        log.error(f"[ALERTA] {nombre}: 0 links. ¿Selector roto o contenido cargado con JavaScript?")
    return links


def modo_links(ctx, fuentes, args):
    total = sum(len(recolectar_links(ctx, n, args.destino)) for n in fuentes)
    log.info(f"\nTotal de links: {total}")
    return 0 if total else 1


def procesar_item(ctx, nombre, url):
    """Fase 2. Devuelve la fila normalizada o None si no hay extractor o no hubo respuesta."""
    if nombre not in extractores.DETALLE:
        log.warning(f"   PENDIENTE: no hay extractor para '{nombre}' en extractores.py")
        return None
    respuestas = {}

    def obtener(u):
        if u.endswith("/GeneralesWeb/"):             # tipo de cambio: una vez por corrida
            if u not in ctx.cache:
                ctx.cache[u] = ctx.pedir(nombre, u)
            return ctx.cache[u]
        respuestas[u] = ctx.pedir(nombre, u)
        return respuestas[u]

    datos = extractores.extraer_detalle(nombre, url, obtener)
    if datos is None:
        return None
    fila = normalizar_fila({**datos, "Agencia": ctx.cfg["fuentes"][nombre]["agencia"], "URL": url})
    ctx.dbg.inspeccionar(url, fila)
    if fila_incompleta(fila):
        for u, texto in respuestas.items():
            ctx.dbg.guardar_html(u, texto)
    return fila


def modo_probar_url(ctx, fuentes, args):
    """Imprime la fila extraida de una URL. No escribe en el Excel."""
    ctx.dbg.cfg["activo"] = True
    return 0 if procesar_item(ctx, args.fuente_url, args.url) else 1


def guardar(ctx, pendientes, modo):
    """pendientes: [(fuente, url)]. Guarda por lotes; ante Ctrl+C vuelca lo acumulado."""
    guardadas, errores, lote = [], [], []
    ctx.guardadas, ctx.errores = guardadas, errores
    tam = ctx.cfg["almacenamiento"]["flush_cada"]
    pool = ThreadPoolExecutor(max_workers=ctx.cfg["concurrencia"]["workers_detalle"])
    futs = {pool.submit(procesar_item, ctx, n, u): u for n, u in pendientes}
    try:
        for i, fut in enumerate(as_completed(futs), 1):
            try:
                fila = fut.result()
                problemas = validar_fila(fila) if fila else ["sin datos"]
            except Exception as e:
                problemas = [repr(e)]
            if problemas:
                errores.append({"url": futs[fut], "error": "; ".join(problemas)})
                continue
            lote.append(fila)
            guardadas.append(fila)
            if len(lote) >= tam:
                ctx.almacen.upsert(lote, modo)
                lote.clear()
            log.info(f"   [{i}/{len(futs)}] {fila['Nombre del viaje']}")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        ctx.almacen.upsert(lote, modo)


def modo_extraer(ctx, fuentes, args):
    listas = [n for n in fuentes if n in extractores.DETALLE]
    for n in set(fuentes) - set(listas):
        log.warning(f"[{n}] PENDIENTE: sin extractor de detalle, se omite")
    pendientes = [(n, u) for n in listas for u in recolectar_links(ctx, n, args.destino)]
    if not pendientes:
        log.warning("Nada que extraer")
        return 1
    if not args.actualizar:
        capturadas = {f["URL"] for f in ctx.almacen.leer()}
        total = len(pendientes)
        pendientes = [(n, u) for n, u in pendientes if u not in capturadas]
        log.info(f"\nYa capturados (se omiten): {total - len(pendientes)} | nuevos: {len(pendientes)}")
    guardar(ctx, pendientes, "historial")
    return 0


def modo_enriquecer(ctx, fuentes, args):
    por_agencia = {ctx.cfg["fuentes"][n]["agencia"]: n for n in fuentes if n in extractores.DETALLE}
    vigentes = {f["URL"]: f for f in ctx.almacen.leer()}           # el ultimo registro de cada viaje
    pendientes = [(por_agencia[f["Agencia"]], f["URL"]) for f in vigentes.values()
                  if f["Agencia"] in por_agencia and f["URL"] and fila_incompleta(f)]
    log.info(f"Filas incompletas a re-visitar: {len(pendientes)}")
    if pendientes:
        guardar(ctx, pendientes, "rellenar")
    return 0


def generar_reporte(ctx, modo, t0):
    guardadas, errores = getattr(ctx, "guardadas", []), getattr(ctx, "errores", [])
    incompletas = sum(map(fila_incompleta, guardadas))
    reporte = {
        "timestamp": datetime.now().isoformat(), "modo": modo,
        "guardadas": len(guardadas), "incompletas": incompletas,
        "errores": len(errores), "detalle_errores": errores[:20],
        "tiempo_seg": round(time.time() - t0, 1), "http": ctx.monitor.resumen(),
        "proxies": ctx.proxies.stats if ctx.proxies else None,
    }
    ctx.dbg.resumen(len(guardadas))
    if guardadas and incompletas / len(guardadas) > 0.2:
        log.error(f"[ALERTA] {incompletas}/{len(guardadas)} filas incompletas: revisar extractores")
    ruta = Path(ctx.cfg["logs"]["directorio"]) / f"reporte_{datetime.now():%Y%m%d_%H%M%S}.json"
    ruta.write_text(json.dumps(reporte, indent=2, ensure_ascii=False), encoding="utf-8")
    log.info(f"Reporte: logs/{ruta.name}")


MODOS = {"acceso": modo_acceso, "links": modo_links, "probar-url": modo_probar_url,
         "extraer": modo_extraer, "enriquecer": modo_enriquecer}


def main(argv=None):
    for flujo in (sys.stdout, sys.stderr):
        flujo.reconfigure(encoding="utf-8", errors="replace")     # acentos en consola Windows
    comun = argparse.ArgumentParser(add_help=False)
    comun.add_argument("--fuente", help="solo una fuente del config")
    comun.add_argument("--destino", help="solo un destino del config")
    p = argparse.ArgumentParser(description="Scraper de itinerarios")
    sub = p.add_subparsers(dest="modo", required=True)
    for modo in MODOS:
        s = sub.add_parser(modo, parents=[comun])
        if modo == "extraer":
            s.add_argument("--actualizar", action="store_true", help="releer tambien lo ya capturado")
        if modo == "probar-url":
            s.add_argument("fuente_url")
            s.add_argument("url")
    args = p.parse_args(argv)

    cfg = cargar_config()
    configurar_logger(cfg["logs"]["directorio"], cfg["logs"]["nivel"])
    pedidas = [args.fuente, getattr(args, "fuente_url", None)]
    for nombre in filter(None, pedidas):
        if nombre not in cfg["fuentes"]:
            p.error(f"fuente desconocida '{nombre}'. Opciones: {', '.join(cfg['fuentes'])}")
    fuentes = [args.fuente] if args.fuente else list(cfg["fuentes"])

    ctx, t0 = Contexto(cfg), time.time()
    log.info("=" * 70)
    log.info(f"{args.modo.upper()} | fuentes: {', '.join(fuentes)} | {len(COLUMNAS)} columnas")
    log.info("=" * 70)
    try:
        return MODOS[args.modo](ctx, fuentes, args)
    except KeyboardInterrupt:
        log.warning("INTERRUMPIDO. Al re-ejecutar no se duplican filas.")
        return 130
    finally:
        generar_reporte(ctx, args.modo, t0)


if __name__ == "__main__":
    sys.exit(main())
