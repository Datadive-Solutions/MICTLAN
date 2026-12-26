# Estándar de flujo de trabajo: extracción, tratamiento y almacenamiento de datos web

> Documento de referencia para replicar en otros proyectos el flujo de extracción que hoy corre en
> LastKick (`app/ml/packages/scraper/`). Cada sección describe **cómo funciona hoy** en el proyecto
> y propone **la versión generalizada**: un módulo independiente que se reutiliza sin cambios y solo
> se configura o se extiende en los puntos marcados como `# >>> ADAPTAR`.
>
> Fuente: `scraper_core.py` (infraestructura de red y extractores), `scraper_ligas.py` (pipeline,
> modos, almacenamiento, reporte), `config.yaml` y `.github/workflows/pipeline-diario.yml`.

---

## Índice

0. [Visión general del flujo](#0-visión-general-del-flujo)
1. [Estructura de carpetas estándar](#1-estructura-de-carpetas-estándar)
2. [Configuración centralizada (YAML + defaults)](#2-configuración-centralizada-yaml--defaults)
3. [Logging e impresiones en pantalla](#3-logging-e-impresiones-en-pantalla)
4. [Identidad del cliente: headers y rotación de User-Agents](#4-identidad-del-cliente-headers-y-rotación-de-user-agents)
5. [Rotación de proxies](#5-rotación-de-proxies)
6. [Cliente HTTP con reintentos y alertas de códigos de estado](#6-cliente-http-con-reintentos-y-alertas-de-códigos-de-estado)
7. [Descubrimiento de URLs (catálogo de fuentes y rangos de fechas)](#7-descubrimiento-de-urls-catálogo-de-fuentes-y-rangos-de-fechas)
8. [Parsing: extractores en capas con fallback](#8-parsing-extractores-en-capas-con-fallback)
9. [Tratamiento: normalización, esquema y validación](#9-tratamiento-normalización-esquema-y-validación)
10. [Pipeline en dos fases con concurrencia](#10-pipeline-en-dos-fases-con-concurrencia)
11. [Almacenamiento temporal en Excel: crear, agregar y actualizar](#11-almacenamiento-temporal-en-excel-crear-agregar-y-actualizar)
12. [Modos de ejecución: histórico, incremental, enriquecer](#12-modos-de-ejecución-histórico-incremental-enriquecer)
13. [Reporte de corrida e interrupción segura](#13-reporte-de-corrida-e-interrupción-segura)
14. [Carga a base de datos (opcional)](#14-carga-a-base-de-datos-opcional)
15. [Tests mínimos obligatorios](#15-tests-mínimos-obligatorios)
16. [Automatización (cron / CI)](#16-automatización-cron--ci)
17. [Checklist para arrancar un proyecto nuevo](#17-checklist-para-arrancar-un-proyecto-nuevo)
18. [Lecciones aprendidas en LastKick (anti-patrones)](#18-lecciones-aprendidas-en-lastkick-anti-patrones)

---

## 0. Visión general del flujo

```
                ┌───────────────────────────────────────────────────────────────┐
 config.yaml ──►│  CLI (modo: historico | incremental | enriquecer | programado)  │
                └───────────────┬───────────────────────────────────────────────┘
                                │
                 ┌──────────────▼──────────────┐
                 │ Catálogo de fuentes + fechas│  → lista de "tareas" (fuente, fecha/página)
                 └──────────────┬──────────────┘
                                │
   ┌────────────────┐   ┌───────▼────────┐   ┌──────────────────┐
   │ UserAgentPool  │──►│  HttpClient    │◄──│  ProxyPool       │
   └────────────────┘   │ reintentos +   │   │ descarga/valida/ │
                        │ StatusMonitor  │   │ rota/descarta    │
                        └───────┬────────┘   └──────────────────┘
                                │ HTML
            FASE 1              ▼                         FASE 2
   ┌───────────────────────────────┐         ┌─────────────────────────────────┐
   │ Listados (calendario/índice)  │  IDs    │ Detalle por ID (1..N páginas)   │
   │ → extractores en capas        ├────────►│ → extractores en capas + merge  │
   │ → dedupe vs. IDs ya guardados │ nuevos  │ → normalización + validación    │
   └───────────────────────────────┘         └───────────────┬─────────────────┘
                                                             │ filas (dict)
                          ┌──────────────────────────────────▼───────────────────┐
                          │ Almacenamiento: backup → append/upsert por ID → flush │
                          │ (Excel/CSV temporal)  →  (opcional) upsert a BD       │
                          └──────────────────────────────────┬───────────────────┘
                                                             ▼
                                     Reporte JSON + log rotativo + resumen en pantalla
```

**Principios que rigen todo el flujo** (todos salieron de incidentes reales del proyecto):

| # | Principio | Por qué |
|---|-----------|---------|
| P1 | **Vacío ≠ 0.** Un dato que no se pudo extraer se guarda como `''`/`None`, nunca como `0`. | Permite detectar filas incompletas y re-procesarlas (modo enriquecer). |
| P2 | **Idempotencia por clave natural.** Toda fila tiene un ID único de la fuente; re-ejecutar no duplica. | Permite *resume* tras caídas y re-procesar ventanas sin miedo. |
| P3 | **Escritura incremental con flush.** Se guarda fila por fila (o en lotes pequeños), no al final. | Una caída a mitad de una corrida de horas no pierde lo ya extraído. |
| P4 | **Backup antes de modificar.** Copia con timestamp antes de tocar el archivo maestro. | Reversibilidad total ante un bug del parser. |
| P5 | **Extractores en capas con fallback.** Cada campo se intenta con varios layouts/selectores. | Las webs cambian su HTML sin aviso; un selector único rompe en silencio. |
| P6 | **Merge no destructivo.** Una segunda fuente solo rellena campos vacíos, nunca sobrescribe. | Evita que una página de peor calidad pise datos buenos. |
| P7 | **Rutas ancladas al script, no al `cwd`.** | Correr desde otra carpeta creaba `output/` fantasma. |
| P8 | **Todo parámetro en config, nada mágico en código.** | Ajustar workers, delays o rutas sin tocar lógica. |
| P9 | **Fallos silenciosos = el peor bug.** Si una corrida devuelve 0 resultados donde se esperaban datos, se alerta. | En LastKick varios bugs pasaron semanas sin error visible ("0 días en rango"). |

---

## 1. Estructura de carpetas estándar

```
mi_scraper/
├── config.yaml              # parámetros (sección 2)
├── .env                     # secretos (tokens BD, credenciales de proxy de pago) — NUNCA a git
├── scraper_core.py          # infraestructura reutilizable: red, proxies, UA, status, helpers
├── extractores.py           # >>> ADAPTAR: parsers específicos del sitio
├── esquema.py               # >>> ADAPTAR: columnas, tipos, clave única, validaciones
├── almacenamiento.py        # Excel/CSV: backup, append, upsert, lectura de IDs
├── pipeline.py              # CLI + modos + fases + reporte
├── output/                  # archivo maestro (Excel/CSV)
├── backups/                 # copias con timestamp antes de cada escritura
├── logs/                    # scraper.log rotativo + reporte_YYYYMMDD_HHMMSS.json
├── debug_html/              # (solo desarrollo) HTML crudo de páginas que fallaron
└── tests/
    ├── fixtures_html/       # HTML guardados de páginas reales para tests offline
    └── test_extractores.py
```

En LastKick `scraper_core.py` concentra red + extractores y `scraper_ligas.py` concentra catálogo,
almacenamiento y modos. Para un proyecto nuevo se recomienda separar `extractores.py` y `esquema.py`,
que son **lo único que cambia entre sitios**.

### Anclar rutas al script (P7)

```python
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent

def anclar(ruta: str) -> Path:
    """Rutas relativas se resuelven contra la carpeta del script, no contra el cwd."""
    p = Path(ruta)
    return p if p.is_absolute() else SCRIPT_DIR / p
```

---

## 2. Configuración centralizada (YAML + defaults)

**Hoy en LastKick:** `CONFIG_DEFAULT` en código + `config.yaml` que solo sobrescribe lo que cambia,
combinados con un merge recursivo. Las rutas se anclan una sola vez al cargar.

### Plantilla `config.yaml`

```yaml
proyecto:
  nombre: "mi_scraper"
  base_url: "https://www.ejemplo.com"          # >>> ADAPTAR

red:
  timeout: 20                 # segundos por request
  max_reintentos: 3
  delay_entre_requests: 1.0   # por worker
  jitter: 0.5                 # +- aleatorio sobre el delay
  forzar_encoding: "utf-8"    # null para confiar en el header de la respuesta

proxies:
  habilitado: true
  fuente: "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&proxy_format=protocolipport&format=text&protocol=http"
  url_validacion: "https://www.ejemplo.com/pagina-ligera"   # >>> ADAPTAR
  texto_validacion: ["<title>", "id=\"main\""]             # >>> ADAPTAR: marca de "página real"
  objetivo: 16                # se detiene al validar N proxies funcionales
  max_candidatos: 180
  validadores: 50             # threads para validar
  timeout_validacion: 2
  refresco_minutos: 15

user_agents:
  rotar: true
  modo: "por_request"         # por_request | por_sesion | fijo

concurrencia:
  workers_listado: 6          # Fase 1
  workers_detalle: 8          # Fase 2

almacenamiento:
  formato: "xlsx"             # xlsx | csv
  directorio: "./output"
  archivo: "datos.xlsx"
  hoja: "datos"
  backup_antes_de_actualizar: true
  directorio_backups: "./backups"
  max_backups: 30
  flush_cada: 25              # filas por guardado (xlsx); csv guarda fila por fila

incremental:
  ventana_reprocesar_dias: 7

debug:
  activo: false               # true durante el desarrollo de extractores
  guardar_html_fallido: true
  directorio_html: "./debug_html"
  muestra_filas: 3            # imprime las primeras N filas extraídas completas

logs:
  directorio: "./logs"
  nivel: "INFO"
```

### Carga con defaults y merge recursivo

```python
import os, yaml
from copy import deepcopy

CONFIG_DEFAULT = {
    "red": {"timeout": 20, "max_reintentos": 3, "delay_entre_requests": 1.0,
            "jitter": 0.5, "forzar_encoding": "utf-8"},
    "proxies": {"habilitado": False, "objetivo": 16, "max_candidatos": 180,
                "validadores": 50, "timeout_validacion": 2, "refresco_minutos": 15},
    "user_agents": {"rotar": True, "modo": "por_request"},
    "concurrencia": {"workers_listado": 6, "workers_detalle": 8},
    "almacenamiento": {"formato": "xlsx", "directorio": "./output", "archivo": "datos.xlsx",
                       "hoja": "datos", "backup_antes_de_actualizar": True,
                       "directorio_backups": "./backups", "max_backups": 30, "flush_cada": 25},
    "incremental": {"ventana_reprocesar_dias": 7},
    "debug": {"activo": False, "guardar_html_fallido": True,
              "directorio_html": "./debug_html", "muestra_filas": 3},
    "logs": {"directorio": "./logs", "nivel": "INFO"},
}

def merge_dicts(base: dict, override: dict) -> dict:
    out = deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(out.get(k), dict) and isinstance(v, dict):
            out[k] = merge_dicts(out[k], v)
        else:
            out[k] = v
    return out

def cargar_config(ruta="config.yaml") -> dict:
    ruta = anclar(ruta)
    cfg = deepcopy(CONFIG_DEFAULT)
    if ruta.exists():
        with open(ruta, encoding="utf-8") as f:
            cfg = merge_dicts(cfg, yaml.safe_load(f) or {})
    # anclar rutas UNA sola vez aquí
    a = cfg["almacenamiento"]
    a["directorio"] = str(anclar(a["directorio"]))
    a["directorio_backups"] = str(anclar(a["directorio_backups"]))
    cfg["logs"]["directorio"] = str(anclar(cfg["logs"]["directorio"]))
    cfg["debug"]["directorio_html"] = str(anclar(cfg["debug"]["directorio_html"]))
    return cfg
```

> Nota: LastKick usa `dict(CONFIG_DEFAULT)` (copia superficial). Con `deepcopy` se evita que
> modificar el config cargado altere los defaults del módulo.

---

## 3. Logging e impresiones en pantalla

Dos canales con propósitos distintos:

| Canal | Destino | Nivel | Uso |
|-------|---------|-------|-----|
| **Log de archivo** | `logs/scraper.log` rotativo (10 MB × 30) | DEBUG/INFO | Auditoría permanente, timestamps, CI. |
| **Consola** | stdout | INFO | Progreso legible mientras corre. |
| **Debug de desarrollo** | stdout + `debug_html/` | solo con `debug.activo` | Pulir extractores: ver qué se extrajo, qué faltó, guardar el HTML. |

### Logger estándar (igual al del proyecto)

```python
import logging, logging.handlers, os

def configurar_logger(dir_logs="logs", nivel="INFO", nombre="scraper"):
    os.makedirs(dir_logs, exist_ok=True)
    logger = logging.getLogger(nombre)
    if logger.handlers:                     # evita handlers duplicados si se llama 2 veces
        return logger
    logger.setLevel(getattr(logging, nivel, logging.INFO))
    fh = logging.handlers.RotatingFileHandler(
        os.path.join(dir_logs, f"{nombre}.log"),
        maxBytes=10 * 1024 * 1024, backupCount=30, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s",
                                      datefmt="%Y-%m-%d %H:%M:%S"))
    ch = logging.StreamHandler()
    ch.setFormatter(logging.Formatter("%(message)s"))
    ch.setLevel(logging.INFO)
    logger.addHandler(fh); logger.addHandler(ch)
    return logger

log = configurar_logger()
```

### Convenciones de impresión usadas en el proyecto

- **Prefijos por subsistema** entre corchetes: `[PROXY]`, `[RESUME]`, `[INCREMENTAL]`, `[CAL 22/12/26 mex.1]`, `[FASE 1]`.
- **Banners** con `"=" * 70` al inicio/fin de cada etapa (refresco de proxies, inicio de scraping, reporte).
- **Progreso cada N unidades** (no por cada una): Fase 1 cada 200 tareas, Fase 2 cada 25 filas, con ETA:

```python
if procesados % 25 == 0 or procesados == total:
    vel = procesados / max(time.time() - t0, 1e-9)
    eta_min = (total - procesados) / vel / 60 if vel else 0
    log.info(f"   [{procesados}/{total}] {fila.get('Titulo','?')} | ETA: {eta_min:.0f} min")
```

- **Contadores compartidos entre threads** protegidos con `threading.Lock()` (el `_prog` del proyecto).

### Modo debug para la fase de pulido de extractores

Mientras se ajustan los selectores, lo que más ayuda es ver **qué campos quedaron vacíos y en qué
URL**, y tener el HTML guardado para iterar offline sin volver a pedir la página.

```python
import json, hashlib
from pathlib import Path

class Debugger:
    def __init__(self, cfg_debug: dict):
        self.activo = cfg_debug.get("activo", False)
        self.guardar_html = cfg_debug.get("guardar_html_fallido", True)
        self.dir_html = Path(cfg_debug.get("directorio_html", "debug_html"))
        self.muestra = cfg_debug.get("muestra_filas", 3)
        self._mostradas = 0
        self._vacios = {}               # campo -> conteo de veces vacío
        self._lock = threading.Lock()

    def inspeccionar(self, url: str, fila: dict, html: str | None, criticos: list[str]):
        """Llamar después de extraer cada fila."""
        vacios = [k for k, v in fila.items() if v in ("", None)]
        with self._lock:
            for k in vacios:
                self._vacios[k] = self._vacios.get(k, 0) + 1
            if self.activo and self._mostradas < self.muestra:
                self._mostradas += 1
                print("\n" + "-" * 70)
                print(f"[DEBUG] {url}")
                print(json.dumps(fila, ensure_ascii=False, indent=2))
                print(f"[DEBUG] vacíos: {vacios or 'ninguno'}")
        faltan_criticos = [c for c in criticos if fila.get(c) in ("", None)]
        if faltan_criticos and self.guardar_html and html:
            self.dir_html.mkdir(parents=True, exist_ok=True)
            nombre = hashlib.md5(url.encode()).hexdigest()[:12] + ".html"
            (self.dir_html / nombre).write_text(html, encoding="utf-8")
            log.warning(f"[DEBUG] faltan {faltan_criticos} en {url} -> debug_html/{nombre}")

    def resumen(self, total_filas: int):
        """Tabla de cobertura por campo al final de la corrida."""
        if not total_filas:
            return
        log.info("[DEBUG] Cobertura por campo (% lleno):")
        for campo, n in sorted(self._vacios.items(), key=lambda x: -x[1]):
            log.info(f"   {campo:<30} {100 * (1 - n / total_filas):5.1f}%")
```

La tabla de cobertura es la herramienta principal para decidir cuándo un extractor está "listo":
un campo al 40% indica un layout no cubierto; un campo al 0% indica un selector roto.

---

## 4. Identidad del cliente: headers y rotación de User-Agents

**Hoy en LastKick:** un único `HEADERS` fijo que imita a Chrome 144 en Windows, con todos los headers
`Sec-Ch-Ua*` / `Sec-Fetch-*`, `Accept-Language` del país, un `Referer` del mismo dominio y
**cookies de región** (`COOKIES_ESPN`) para que el sitio sirva siempre la misma edición/idioma.
No hay rotación de UA: la variabilidad la aporta la rotación de proxies.

**Generalización:** un pool de *perfiles completos*, no solo de strings de UA. Rotar el UA sin
rotar los `Sec-Ch-Ua` coherentes es una huella fácil de detectar (un UA de Firefox con
`Sec-Ch-Ua: "Chromium"` no existe en el mundo real).

```python
import random

PERFILES_NAVEGADOR = [
    {   # Chrome / Windows
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36",
        "Sec-Ch-Ua": '"Chromium";v="144", "Google Chrome";v="144", "Not?A_Brand";v="24"',
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": '"Windows"',
    },
    {   # Chrome / macOS
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36",
        "Sec-Ch-Ua": '"Chromium";v="144", "Google Chrome";v="144", "Not?A_Brand";v="24"',
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": '"macOS"',
    },
    {   # Firefox / Windows (Firefox no envía Sec-Ch-Ua)
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:135.0) Gecko/20100101 Firefox/135.0",
    },
    {   # Edge / Windows
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36 Edg/144.0.0.0",
        "Sec-Ch-Ua": '"Chromium";v="144", "Microsoft Edge";v="144", "Not?A_Brand";v="24"',
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": '"Windows"',
    },
]

HEADERS_BASE = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",      # >>> ADAPTAR al país del sitio
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
    "Cache-Control": "max-age=0",
}

class UserAgentPool:
    """modo: 'por_request' (un perfil al azar en cada request),
             'por_sesion' (un perfil fijo por proxy -> coherencia IP/UA),
             'fijo'       (siempre el primero; útil para depurar)."""

    def __init__(self, perfiles=None, modo="por_request", referer=None, cookies=None):
        self.perfiles = perfiles or PERFILES_NAVEGADOR
        self.modo = modo
        self.referer = referer
        self.cookies = cookies or {}
        self._por_clave = {}
        self._lock = threading.Lock()

    def headers(self, clave_sesion: str | None = None) -> dict:
        if self.modo == "fijo":
            perfil = self.perfiles[0]
        elif self.modo == "por_sesion" and clave_sesion:
            with self._lock:
                perfil = self._por_clave.setdefault(clave_sesion, random.choice(self.perfiles))
        else:
            perfil = random.choice(self.perfiles)
        h = {**HEADERS_BASE, **perfil}
        if self.referer:
            h["Referer"] = self.referer
        return h
```

Recomendaciones:
- **`por_sesion` con proxies**: un mismo proxy siempre presenta el mismo navegador (más realista).
- Mantener las versiones de los UA razonablemente actuales; un Chrome de hace 3 años destaca.
- Las **cookies de región/idioma** van aparte del UA y conviene fijarlas: garantizan que el HTML
  tenga siempre el mismo idioma y formato de fecha (en LastKick, `edition=espn-es-mx`).
- Revisar y respetar el `robots.txt` y los términos del sitio; usar delays razonables (sección 6).

---

## 5. Rotación de proxies

**Hoy en LastKick:** clase `ProxyManager` en `scraper_core.py`. Ciclo de vida:

1. **Descarga** una lista pública (ProxyScrape API, formato `http://IP:PUERTO`), filtrada con regex.
2. **Baraja** y toma hasta `MAX_PROXIES_VALIDAR=180` candidatos.
3. **Valida en paralelo** (50 threads, timeout 2 s) pidiendo una página real del sitio objetivo y
   comprobando que el cuerpo contenga un **marcador de contenido** (`'Scoreboard'`/`'ScoreCell'`),
   no solo `status == 200` (muchos proxies devuelven 200 con una página de error propia).
4. **Corta temprano** al alcanzar el objetivo (16 funcionales) cancelando los futures restantes.
5. **Rota round-robin** con índice protegido por lock.
6. **Descarta** el proxy que falla (excepción, 202 u otro código ≠ 200).
7. **Refresca** cada 15 minutos o **forzado** cuando el pool queda vacío, con *double-checked
   locking* para que N threads no refresquen a la vez y un *cooldown* de 10 s para forzados.

### Versión generalizada

```python
import re, time, random, threading, requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

class ProxyPool:
    PATRON = re.compile(r"^(https?|socks5)://[\w.\-]+:\d+$")

    def __init__(self, cfg: dict, headers_fn, cookies=None, proveedor=None):
        """
        cfg        -> sección 'proxies' del config
        headers_fn -> callable que devuelve headers (UserAgentPool.headers)
        proveedor  -> callable opcional que devuelve list[str] de proxies
                      (para proxies de pago / archivo local en vez de la API pública)
        """
        self.cfg = cfg
        self.headers_fn = headers_fn
        self.cookies = cookies or {}
        self.proveedor = proveedor or self._descargar_lista_publica
        self.validos: list[str] = []
        self.idx = 0
        self.ultimo_refresco = 0.0
        self.lock = threading.Lock()
        self.refresh_lock = threading.Lock()
        self.stats = {"descartados": 0, "refrescos": 0}

    # ---------- obtención ----------
    def _descargar_lista_publica(self) -> list[str]:
        try:
            r = requests.get(self.cfg["fuente"], timeout=20)
            if r.status_code != 200:
                log.warning(f"[PROXY] lista pública devolvió {r.status_code}")
                return []
            return [l.strip() for l in r.text.splitlines() if self.PATRON.match(l.strip())]
        except Exception as e:
            log.warning(f"[PROXY] error descargando lista: {e}")
            return []

    # ---------- validación ----------
    def _validar(self, proxy: str) -> bool:
        try:
            r = requests.get(self.cfg["url_validacion"], headers=self.headers_fn(proxy),
                             cookies=self.cookies, proxies={"http": proxy, "https": proxy},
                             timeout=self.cfg.get("timeout_validacion", 2))
            if r.status_code != 200:
                return False
            marcas = self.cfg.get("texto_validacion") or []
            return all(m in r.text for m in marcas) if marcas else True
        except Exception:
            return False

    # ---------- refresco ----------
    def refrescar(self, forzar=False):
        ttl = self.cfg.get("refresco_minutos", 15) * 60
        def _vigente():
            return self.validos and (time.time() - self.ultimo_refresco) < ttl
        if not forzar and _vigente():
            return
        with self.refresh_lock:                       # double-checked locking
            if not forzar and _vigente():
                return
            if forzar and self.validos and (time.time() - self.ultimo_refresco) < 10:
                return                                # otro thread acaba de refrescar
            log.info("=" * 70)
            log.info(f"[PROXY] REFRESCANDO - {datetime.now():%H:%M:%S}")
            crudos = self.proveedor()
            random.shuffle(crudos)
            candidatos = crudos[: self.cfg.get("max_candidatos", 180)]
            objetivo = self.cfg.get("objetivo", 16)
            nuevos = []
            with ThreadPoolExecutor(max_workers=self.cfg.get("validadores", 50)) as ex:
                futs = {ex.submit(self._validar, p): p for p in candidatos}
                for f in as_completed(futs):
                    if f.result():
                        nuevos.append(futs[f])
                        if len(nuevos) >= objetivo:
                            for pend in futs:
                                pend.cancel()
                            break
            with self.lock:
                if nuevos:
                    self.validos, self.idx = nuevos, 0
                self.ultimo_refresco = time.time()
                self.stats["refrescos"] += 1
            estado = "objetivo alcanzado" if len(nuevos) >= objetivo else "pool agotado"
            log.info(f"[PROXY] {len(nuevos)}/{len(candidatos)} funcionales ({estado})")
            if not nuevos:
                log.error("[PROXY] ALERTA: 0 proxies válidos -> las requests irán sin proxy")
            log.info("=" * 70)

    # ---------- uso ----------
    def obtener(self) -> str | None:
        with self.lock:
            if not self.validos:
                return None
            p = self.validos[self.idx % len(self.validos)]
            self.idx += 1
            return p

    def descartar(self, proxy: str | None):
        if not proxy:
            return
        with self.lock:
            if proxy in self.validos:
                self.validos.remove(proxy)
                self.stats["descartados"] += 1
        if not self.validos:
            self.refrescar(forzar=True)

    @staticmethod
    def como_dict(proxy: str | None):
        return {"http": proxy, "https": proxy} if proxy else None
```

Puntos de adaptación por proyecto:

| Parámetro | Qué decidir |
|-----------|-------------|
| `url_validacion` | Una página **ligera** del sitio objetivo (no Google): valida que el proxy alcanza *ese* sitio. |
| `texto_validacion` | Un fragmento que solo aparece en la página real (no en captchas ni páginas de bloqueo). |
| `proveedor` | Lista pública (gratis, inestable) / proxies de pago (estables, rotan solos) / archivo local. |
| `objetivo` | ≈ `workers_detalle × 2`. Más proxies que workers para que un descarte no frene a nadie. |
| `habilitado: false` | Para sitios que no bloquean o en desarrollo local: `obtener()` devuelve `None` = conexión directa. |

> **Ojo con proxies gratuitos:** pueden alterar respuestas (inyectar contenido, cambiar
> `Content-Type`). En LastKick esto causó *mojibake*: el proxy quitaba el `charset` y `requests`
> decodificaba UTF-8 como ISO-8859-1. Solución: forzar `resp.encoding` (sección 6). Nunca enviar
> credenciales ni cookies de sesión de un usuario real a través de proxies públicos.

---

## 6. Cliente HTTP con reintentos y alertas de códigos de estado

**Hoy en LastKick:** `obtener_html(url, proxy_mgr)`:
- refresca proxies si toca, hasta 3 intentos, cada uno con un proxy distinto;
- `200` → fuerza `utf-8` y devuelve el texto;
- `202` (ESPN lo devuelve cuando "aún prepara" la página o detecta bot) → descarta el proxy, refresca si el pool quedó vacío, reintenta;
- cualquier otro código o excepción → descarta el proxy y reintenta;
- agotados los intentos → `None` (el llamador decide; la fila queda con vacíos y la recoge el modo enriquecer).

**Lo que falta y se agrega en la versión estándar:** visibilidad. Hoy los códigos distintos de 200
se descartan en silencio. Para la fase temprana de desarrollo y aseguramiento de la información se
necesita saber **qué códigos devuelve el sitio, con qué frecuencia y en qué URLs**.

### Tabla de decisión por código

| Código | Significado típico en scraping | Acción | Alerta |
|--------|-------------------------------|--------|--------|
| 200 | OK | Validar contenido (puede ser página de bloqueo con 200) | — |
| 202 | Aceptado / en proceso / anti-bot suave | Descartar proxy, reintentar | WARN si > 10% |
| 301/302/307 | Redirección | `requests` la sigue; si termina en login/captcha → bloqueo | WARN si URL final ≠ dominio |
| 304 | No modificado | Solo con caché condicional | — |
| 400 | URL mal formada | **No reintentar**: bug nuestro | ERROR inmediato |
| 401/403 | Prohibido / bloqueo de IP o UA | Descartar proxy, cambiar UA, reintentar | WARN; ERROR si > 30% |
| 404 | No existe | **No reintentar**; registrar (puede ser normal: fecha sin datos) | INFO; WARN si es URL de detalle |
| 410 | Eliminado permanentemente | No reintentar | INFO |
| 429 | Rate limit | Respetar `Retry-After`, backoff exponencial, bajar workers | WARN siempre |
| 5xx | Error del servidor | Backoff y reintentar mismo/otro proxy | WARN; ERROR si persiste |
| Timeout/ConnectionError | Proxy muerto o red | Descartar proxy, reintentar | Solo conteo |
| 200 + contenido vacío/captcha | Bloqueo disfrazado | Descartar proxy, reintentar | WARN |

### `StatusMonitor`: contabilidad y alertas de códigos

```python
from collections import Counter, defaultdict

class StatusMonitor:
    """Cuenta códigos por dominio/tipo de página y dispara alertas por umbral.
    En desarrollo: imprime cada código no-200 al vuelo. En producción: solo umbrales + resumen."""

    UMBRALES = {          # fracción de respuestas que dispara alerta (mínimo 20 muestras)
        "403": 0.30, "429": 0.05, "5xx": 0.20, "bloqueo": 0.10, "excepcion": 0.50,
    }

    def __init__(self, verbose=False):
        self.verbose = verbose
        self.conteo = Counter()
        self.ejemplos = defaultdict(list)       # código -> primeras URLs
        self.alertadas = set()
        self.lock = threading.Lock()

    @staticmethod
    def _grupo(codigo: str) -> str:
        return "5xx" if codigo.isdigit() and codigo.startswith("5") else codigo

    def registrar(self, url: str, codigo: int | str, detalle: str = ""):
        codigo = str(codigo)
        with self.lock:
            self.conteo[codigo] += 1
            self.conteo["_total"] += 1
            if len(self.ejemplos[codigo]) < 5:
                self.ejemplos[codigo].append(url)
            total = self.conteo["_total"]
            grupo = self._grupo(codigo)
            n_grupo = sum(v for k, v in self.conteo.items() if self._grupo(k) == grupo)
        if self.verbose and codigo != "200":
            log.info(f"   [HTTP {codigo}] {url} {detalle}")
        umbral = self.UMBRALES.get(grupo)
        if umbral and total >= 20 and n_grupo / total >= umbral and grupo not in self.alertadas:
            self.alertadas.add(grupo)
            log.error(f"[ALERTA HTTP] '{grupo}' en {n_grupo}/{total} respuestas "
                      f"({100*n_grupo/total:.0f}%). Ejemplos: {self.ejemplos[codigo][:3]}")
        if codigo == "400":
            log.error(f"[ALERTA HTTP] 400 en {url}: revisar construcción de la URL")

    def resumen(self) -> dict:
        with self.lock:
            total = self.conteo.get("_total", 0)
            dist = {k: v for k, v in sorted(self.conteo.items()) if k != "_total"}
        log.info(f"[HTTP] {total} respuestas: " +
                 ", ".join(f"{k}={v}" for k, v in dist.items()))
        return {"total": total, "por_codigo": dist,
                "ejemplos": {k: v for k, v in self.ejemplos.items()}}
```

Si se quiere notificar fuera de la consola (Slack, correo, Discord), basta con agregar un
callback `on_alerta(mensaje)` al monitor; en desarrollo la consola + log es suficiente.

### `HttpClient`: une proxies + UA + monitor + reintentos

```python
import time, random, requests

PAGINA_BLOQUEO = ("captcha", "access denied", "are you a robot", "cf-chl")   # >>> ADAPTAR

class HttpClient:
    NO_REINTENTAR = {400, 404, 410}

    def __init__(self, cfg_red, proxies: ProxyPool | None, uas: UserAgentPool,
                 monitor: StatusMonitor, marcador_contenido: str | None = None):
        self.cfg = cfg_red
        self.proxies = proxies
        self.uas = uas
        self.monitor = monitor
        self.marcador = marcador_contenido   # texto que confirma página real (opcional)

    def _dormir(self):
        base = self.cfg.get("delay_entre_requests", 1.0)
        jit = self.cfg.get("jitter", 0.0)
        time.sleep(max(0.0, base + random.uniform(-jit, jit)))

    def get(self, url: str) -> str | None:
        if self.proxies:
            self.proxies.refrescar()
        intentos = self.cfg.get("max_reintentos", 3)
        for intento in range(1, intentos + 1):
            proxy = self.proxies.obtener() if self.proxies else None
            try:
                r = requests.get(url, headers=self.uas.headers(proxy),
                                 cookies=self.uas.cookies,
                                 proxies=ProxyPool.como_dict(proxy),
                                 timeout=self.cfg.get("timeout", 20))
            except requests.RequestException as e:
                self.monitor.registrar(url, "excepcion", type(e).__name__)
                if self.proxies: self.proxies.descartar(proxy)
                continue
            finally:
                self._dormir()

            codigo = r.status_code
            if codigo == 200:
                if self.cfg.get("forzar_encoding"):
                    r.encoding = self.cfg["forzar_encoding"]   # evita mojibake por proxies
                texto = r.text
                bajo = texto[:5000].lower()
                if any(m in bajo for m in PAGINA_BLOQUEO) or (
                        self.marcador and self.marcador not in texto):
                    self.monitor.registrar(url, "bloqueo", f"intento {intento}")
                    if self.proxies: self.proxies.descartar(proxy)
                    continue
                self.monitor.registrar(url, 200)
                return texto

            self.monitor.registrar(url, codigo, f"intento {intento}")
            if codigo in self.NO_REINTENTAR:
                return None
            if codigo == 429:
                espera = int(r.headers.get("Retry-After", 0) or 0) or 2 ** intento
                time.sleep(min(espera, 60))
            elif 500 <= codigo < 600:
                time.sleep(2 ** intento)
            if self.proxies:
                self.proxies.descartar(proxy)      # 202/403/429/5xx: este proxy no sirve ahora
        return None
```

> `marcador_contenido` es opcional y global; si cada tipo de página tiene un marcador distinto,
> pásalo como argumento de `get(url, marcador=...)`.

---

## 7. Descubrimiento de URLs (catálogo de fuentes y rangos de fechas)

**Hoy en LastKick:** un catálogo declarativo `COMPETICIONES` (código, nombre, tipo, rangos de
fechas). Tres tipos de calendario: `torneo` (ediciones con fechas fijas), `temporada`
(generadores `_t_euro`, `_t_anual`, `_t_mls`) y `continuo` (solo ciertos meses: ventanas FIFA).
Encima, `ALIAS_LIGAS` agrupa códigos (`Top5`, `Clubes`, `Todas`) para la CLI. Las tareas son el
producto `(fuente, fecha)` dentro del rango pedido.

### Patrón generalizado: catálogo + generador de tareas

```python
from datetime import datetime, timedelta

# >>> ADAPTAR: una entrada por "fuente" (sección, categoría, liga, tienda, ciudad...)
CATALOGO = [
    {"codigo": "cat-a", "nombre": "Categoría A", "tipo": "continuo"},
    {"codigo": "cat-b", "nombre": "Categoría B", "tipo": "rangos",
     "rangos": [(datetime(2024, 1, 1), datetime(2024, 6, 30))]},
]

ALIAS = {
    "Todas": {"codigos": [c["codigo"] for c in CATALOGO]},
    "SoloA": {"codigos": ["cat-a"]},
}

# >>> ADAPTAR: plantilla de URL del listado
URL_LISTADO = "{base}/resultados/_/fecha/{fecha:%Y%m%d}/liga/{codigo}"

def rangos_de(fuente, fi, ff):
    if fuente["tipo"] == "continuo":
        return [(fi, ff)]
    return [(max(a, fi), min(b, ff)) for a, b in fuente.get("rangos", []) if not (b < fi or a > ff)]

def dias(rangos):
    for a, b in rangos:
        d = a
        while d <= b:
            yield d
            d += timedelta(days=1)

def generar_tareas(fuentes, fi_por_fuente, ff):
    """fi_por_fuente: datetime único o dict {codigo: datetime} (incremental por fuente)."""
    tareas = []
    for f in fuentes:
        fi = fi_por_fuente.get(f["codigo"], ff) if isinstance(fi_por_fuente, dict) else fi_por_fuente
        tareas += [(f, d) for d in dias(rangos_de(f, fi, ff))]
    return tareas
```

Variantes según el sitio:

| Estructura del sitio | Generador de tareas |
|---------------------|---------------------|
| Listados por fecha (resultados, noticias, boletines) | `(fuente, fecha)` como arriba |
| Paginación numérica (`?page=1..N`) | Iterar páginas hasta que el listado devuelva 0 ítems nuevos |
| Paginación por cursor / "cargar más" | Seguir el `next` del HTML/JSON hasta que no exista |
| Sitemap XML | Parsear `sitemap.xml` y filtrar por patrón de URL / `lastmod` |
| API JSON interna (vista en DevTools → Network) | Preferirla al HTML: más estable y liviana |

**Lecciones del catálogo en LastKick:**
- No hardcodear el año final (`hasta=2026`): un generador que dejó de producir la temporada nueva
  hizo que 10 ligas dejaran de traer datos **sin ningún error**. Calcular `año_actual + 1`.
- No escanear años sin datos: generar rangos solo desde que la fuente existe (`desde=2019`).
- Marcar fuentes "agotadas" (ediciones cerradas) para que el incremental no las repita a diario.
- Si un listado puede incluir **varios días** en una sola página, tomar la fecha del bloque, no la
  de la URL (bug real: partidos guardados con fecha equivocada).

---

## 8. Parsing: extractores en capas con fallback

**Hoy en LastKick** (`scraper_core.py`):
- **Listado** (`extraer_partidos_desde_calendario`): prueba 3 layouts en orden (Scoreboard → ScoreCell → tabla) y usa el primero que devuelva resultados.
- **Detalle**: se pide la página principal **y** una página dedicada de estadísticas; `extraer_teamstats` reconoce 3 layouts distintos y `_merge_stats` combina sin sobrescribir.
- **Selectores por fragmento de clase** (`_clase_contiene('uCTxv','kLVjC')`): las clases CSS ofuscadas (`uCTxv`) cambian parcialmente; buscar por fragmento es más tolerante que por clase exacta.
- **Normalización de etiquetas** (`_normalizar_stat`): mapea textos variables ("Tiros a meta", "Tiros al arco", "Tiros a puerta") a una clave canónica (`tiros_gol`).
- **Deduplicación** dentro de la página cuando el DOM anida el mismo nodo dos veces.
- Cada extractor envuelto en `try/except` → devuelve `VACIO`, nunca rompe la fila completa.

### Plantilla de extractores

```python
import re
from bs4 import BeautifulSoup

VACIO = ""

def clase_contiene(*fragmentos):
    """Matcher de BeautifulSoup tolerante a clases CSS ofuscadas/parciales."""
    def _m(x):
        if not x:
            return False
        s = " ".join(x) if isinstance(x, list) else str(x)
        return all(f in s for f in fragmentos)
    return _m

def texto(nodo) -> str:
    return nodo.get_text(" ", strip=True) if nodo else VACIO

def primero_no_vacio(*funciones, soup):
    """Ejecuta extractores en orden; devuelve el primer resultado no vacío."""
    for fn in funciones:
        try:
            r = fn(soup)
            if r:
                return r
        except Exception as e:
            log.debug(f"[PARSE] {fn.__name__} falló: {e}")
    return VACIO

# ---------- >>> ADAPTAR: un extractor por layout conocido ----------
def _titulo_layout_a(soup):
    return texto(soup.find("h1", class_=clase_contiene("Headline")))

def _titulo_layout_b(soup):
    return texto(soup.select_one("[data-testid='title']"))

def _titulo_meta(soup):                           # último recurso: metadatos
    m = soup.find("meta", property="og:title")
    return m["content"].strip() if m and m.get("content") else VACIO

def extraer_titulo(soup):
    return primero_no_vacio(_titulo_layout_a, _titulo_layout_b, _titulo_meta, soup=soup)

# ---------- listado: devuelve los IDs + datos mínimos ----------
def extraer_listado(soup, fecha_str) -> list[dict]:
    items, vistos = [], set()
    for a in soup.find_all("a", href=True):
        m = re.search(r"/item/(\d+)", a["href"])           # >>> ADAPTAR: patrón del ID
        if not m or m.group(1) in vistos:
            continue
        vistos.add(m.group(1))
        items.append({"id": m.group(1), "fecha": fecha_str, "titulo": texto(a)})
    return items
```

### Normalización de etiquetas variables (patrón `_normalizar_stat`)

Cuando el sitio presenta **pares etiqueta/valor** (tablas de especificaciones, estadísticas, fichas
técnicas), no buscar cada campo por selector: recorrer todas las filas y mapear la etiqueta.

```python
import unicodedata

def sin_acentos(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")

# >>> ADAPTAR: clave canónica -> variantes que puede mostrar el sitio (ya sin acentos, minúsculas)
SINONIMOS = {
    "precio":    ["precio", "precio final", "price"],
    "superficie":["superficie", "m2 construidos", "area"],
    "recamaras": ["recamaras", "habitaciones", "dormitorios"],
}

def normalizar_etiqueta(etiqueta: str) -> str | None:
    e = sin_acentos(etiqueta.strip().lower())
    for clave, variantes in SINONIMOS.items():
        if any(v in e for v in variantes):
            return clave
    return None

def extraer_pares(soup) -> dict:
    pares = {}
    for fila in soup.select("tr, li, div.row"):            # >>> ADAPTAR
        celdas = [c.get_text(strip=True) for c in fila.find_all(["th", "td", "span"]) if c.get_text(strip=True)]
        if len(celdas) >= 2:
            clave = normalizar_etiqueta(celdas[0])
            if clave and clave not in pares:               # el primero gana
                pares[clave] = celdas[1]
    return pares
```

> Orden importa: en LastKick `"tiros"` genérico se evalúa **al final** para no capturar
> "tiros de esquina" o "tiros a meta". Poner siempre las variantes más específicas primero.

### Merge no destructivo entre fuentes (P6)

```python
def merge_relleno(base: dict, extra: dict) -> dict:
    """Rellena solo claves vacías de `base` con valores de `extra`. Nunca sobrescribe."""
    for k, v in extra.items():
        if base.get(k) in ("", None) and v not in ("", None):
            base[k] = v
    return base
```

### Procesar un ítem completo (patrón `procesar_partido_completo`)

```python
def procesar_item(item: dict, http: HttpClient, dbg: Debugger) -> dict:
    fila = fila_vacia()                                   # sección 9
    fila.update({"ID": item["id"], "Fecha": item["fecha"], "Titulo": item.get("titulo", VACIO)})

    html = http.get(URL_DETALLE.format(id=item["id"]))    # >>> ADAPTAR
    if html:
        soup = BeautifulSoup(html, "lxml")
        merge_relleno(fila, {"Titulo": extraer_titulo(soup)})
        merge_relleno(fila, mapear_pares_a_columnas(extraer_pares(soup)))

    # fuente secundaria opcional (otra pestaña / página de specs)
    if faltan_criticos(fila):
        html2 = http.get(URL_DETALLE_2.format(id=item["id"]))
        if html2:
            merge_relleno(fila, mapear_pares_a_columnas(extraer_pares(BeautifulSoup(html2, "lxml"))))

    fila = normalizar_fila(fila)                          # sección 9
    dbg.inspeccionar(URL_DETALLE.format(id=item["id"]), fila, html, CRITICOS)
    return fila
```

**Regla:** cualquier dato que ya venía del listado (Fase 1) se usa como base y la página de detalle
solo **rellena**; en LastKick el marcador del calendario tiene prioridad sobre el del detalle.

---

## 9. Tratamiento: normalización, esquema y validación

**Hoy en LastKick:** `COLUMNAS_CSV_LIGAS` define el orden fijo de columnas; cada fila nace como
`{col: VACIO for col in COLUMNAS}`; helpers como `_solo_digitos` ("55%" → "55"), `fecha_a_ddmmaa`,
`parsear_goleador_de_linea` normalizan formatos; `validar_fila` exige ID y equipo local;
`_fila_incompleta` detecta filas a re-procesar.

### `esquema.py` estándar

```python
import re
from datetime import datetime

# >>> ADAPTAR: orden = orden de columnas en el Excel
COLUMNAS = ["ID", "Fuente", "Fecha", "Titulo", "Precio", "Superficie", "Recamaras",
            "URL", "Extraido_En"]
CLAVE = "ID"                                   # clave natural única (P2)
CRITICOS = ["ID", "Titulo", "Precio"]          # sin ellos la fila es "incompleta"

# tipo de cada columna -> normalizador
def a_entero(v):
    m = re.search(r"-?\d+", str(v).replace(",", "")) if v not in ("", None) else None
    return int(m.group(0)) if m else ""

def a_decimal(v):
    if v in ("", None):
        return ""
    s = re.sub(r"[^\d,.\-]", "", str(v))
    if s.count(",") and s.count("."):            # 1,234.56
        s = s.replace(",", "")
    elif s.count(",") == 1 and len(s.split(",")[1]) <= 2:   # 1234,56
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return ""

def a_fecha_iso(v, formatos=("%Y%m%d", "%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d")):
    for f in formatos:
        try:
            return datetime.strptime(str(v).strip(), f).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""

def a_texto(v):
    return re.sub(r"\s+", " ", str(v)).strip() if v not in (None,) else ""

TIPOS = {
    "ID": a_texto,            # IDs SIEMPRE como texto (ceros a la izquierda, >15 dígitos en Excel)
    "Fecha": a_fecha_iso,
    "Precio": a_decimal,
    "Superficie": a_decimal,
    "Recamaras": a_entero,
}

def fila_vacia() -> dict:
    return {c: "" for c in COLUMNAS}

def normalizar_fila(fila: dict) -> dict:
    out = fila_vacia()
    for c in COLUMNAS:
        v = fila.get(c, "")
        out[c] = TIPOS.get(c, a_texto)(v) if v not in ("", None) else ""
    out["Extraido_En"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return out

def validar_fila(fila: dict) -> list[str]:
    """Errores que impiden guardar la fila."""
    errores = []
    if not fila.get(CLAVE):
        errores.append(f"{CLAVE} vacío")
    # >>> ADAPTAR: reglas de negocio / rangos plausibles
    if fila.get("Precio") not in ("", None) and fila["Precio"] < 0:
        errores.append("Precio negativo")
    return errores

def fila_incompleta(fila: dict) -> bool:
    """Se guarda, pero se marca para el modo enriquecer."""
    return any(fila.get(c) in ("", None) for c in CRITICOS)
```

Tres niveles de calidad, con tratamiento distinto:

| Nivel | Criterio | Qué se hace |
|-------|----------|-------------|
| **Inválida** | `validar_fila` devuelve errores | No se guarda; va a la hoja/lista de `errores` del reporte. |
| **Incompleta** | Falta algún campo crítico | Se guarda (P1: vacío, no 0) y la recoge `enriquecer --incompletos`. |
| **Completa** | Todo presente | Se guarda. |

**Validaciones de coherencia recomendadas** (en LastKick, un bug invirtió local/visitante y otro
duplicó goles sin error alguno): cruzar campos redundantes cuando existan (p. ej. número de goleadores
= marcador; suma de partes = total), rangos plausibles, y unicidad de la clave.

---

## 10. Pipeline en dos fases con concurrencia

**Hoy en LastKick** (`ejecutar_scraping`):

1. Backup del archivo maestro.
2. Generar tareas `(competición, fecha)`.
3. Cargar IDs ya guardados (**resume**).
4. Crear y llenar el pool de proxies.
5. **Fase 1 — listados** con `ThreadPoolExecutor(6)`: cada tarea devuelve ítems con ID; se
   descartan los ya guardados y los repetidos entre tareas.
6. **Fase 2 — detalle** con `ThreadPoolExecutor(8)`: cada ítem se procesa y **se escribe en cuanto
   termina**, bajo un lock, con `flush()` + `os.fsync()` (P3).
7. Carga opcional a base de datos (Supabase) por lotes.
8. Reporte.

Por qué dos fases: la Fase 1 es barata (1 request por día/fuente) y permite saber **cuántos ítems
nuevos hay antes** de gastar la Fase 2 (2+ requests por ítem). Si la Fase 1 devuelve 0, la corrida
termina en segundos.

### Esqueleto generalizado

```python
import threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed

def ejecutar(fuentes, fi, ff, cfg, http: HttpClient, almacen, dbg: Debugger):
    tareas = generar_tareas(fuentes, fi, ff)
    log.info("=" * 70)
    log.info(f"SCRAPING | fuentes: {len(fuentes)} | tareas: {len(tareas)}")
    log.info("=" * 70)
    if not tareas:
        log.warning("Sin tareas en rango (¿catálogo desactualizado?)")   # P9
        return [], []

    ids_guardados = almacen.ids_existentes()
    log.info(f"[RESUME] {len(ids_guardados)} ya guardados")

    # ---------------- FASE 1 ----------------
    nuevos_items, vistos = [], set()
    prog = {"hechas": 0}
    lock = threading.Lock()

    def tarea_listado(t):
        fuente, fecha = t
        url = URL_LISTADO.format(base=cfg["proyecto"]["base_url"], fecha=fecha, codigo=fuente["codigo"])
        html = http.get(url)
        items = extraer_listado(BeautifulSoup(html, "lxml"), fecha.strftime("%Y%m%d")) if html else []
        for it in items:
            it["fuente"] = fuente["codigo"]
        with lock:
            prog["hechas"] += 1
            if items:
                log.info(f"[LISTADO {fecha:%d/%m/%y} {fuente['codigo']}] {len(items)} ítem(s)")
            if prog["hechas"] % 200 == 0 or prog["hechas"] == len(tareas):
                log.info(f"   [FASE 1] {prog['hechas']}/{len(tareas)}")
        return items

    with ThreadPoolExecutor(max_workers=cfg["concurrencia"]["workers_listado"]) as ex:
        for fut in as_completed([ex.submit(tarea_listado, t) for t in tareas]):
            try:
                for it in fut.result():
                    if it["id"] not in ids_guardados and it["id"] not in vistos:
                        vistos.add(it["id"])
                        nuevos_items.append(it)
            except Exception as e:
                log.warning(f"[FASE 1] tarea falló: {e}")

    log.info(f"Nuevos a procesar: {len(nuevos_items)}")
    if not nuevos_items:
        return [], []

    # ---------------- FASE 2 ----------------
    guardadas, errores = [], []
    t0 = time.time()
    with almacen.sesion_escritura() as escritor:            # sección 11
        with ThreadPoolExecutor(max_workers=cfg["concurrencia"]["workers_detalle"]) as ex:
            futs = {ex.submit(procesar_item, it, http, dbg): it for it in nuevos_items}
            for i, fut in enumerate(as_completed(futs), 1):
                it = futs[fut]
                try:
                    fila = fut.result()
                except Exception as e:
                    errores.append({"id": it["id"], "error": repr(e)})
                    continue
                errs = validar_fila(fila)
                if errs:
                    errores.append({"id": it["id"], "error": "; ".join(errs)})
                    continue
                escritor.agregar(fila)                       # thread-safe, flush cada N
                guardadas.append(fila)
                if i % 25 == 0 or i == len(nuevos_items):
                    vel = i / max(time.time() - t0, 1e-9)
                    log.info(f"   [{i}/{len(nuevos_items)}] ETA {(len(nuevos_items)-i)/vel/60:.0f} min")
    dbg.resumen(len(guardadas))
    return guardadas, errores
```

Ajuste de concurrencia: empezar con `workers_detalle = 2–4` en desarrollo; subir mientras el
`StatusMonitor` no muestre 429/403 crecientes. Más workers que proxies válidos no aporta nada.

---

## 11. Almacenamiento temporal en Excel: crear, agregar y actualizar

**Hoy en LastKick** el archivo temporal es **CSV** (`output/Historial_partidos.csv`, UTF-8 con BOM
para que Excel lo abra con acentos correctos), con:
- `hacer_backup()` → copia con timestamp en `backups/` antes de cada corrida;
- `cargar_ids_existentes()` → set de IDs para *resume*;
- **append** fila por fila (`modo 'a'`) con `flush` + `fsync`;
- **actualización en sitio** (modo enriquecer): lee todo, reemplaza las filas corregidas por ID en
  un índice `{id: fila}` y reescribe el archivo completo tras hacer backup.

Para Excel (`.xlsx`) la lógica es la misma, pero hay diferencias técnicas importantes:

| Tema | CSV | XLSX |
|------|-----|------|
| Append real | Sí: abrir en `'a'` y escribir una línea | **No**: hay que cargar el libro, añadir filas y guardar el archivo completo |
| Costo de guardar | O(1) por fila | O(n) por guardado → guardar en **lotes** (`flush_cada`) |
| Archivo abierto por el usuario en Excel (Windows) | Normalmente se puede escribir | `PermissionError`: Excel bloquea el archivo |
| Tipos | Todo es texto | Conserva números/fechas; **IDs largos se corrompen** si se guardan como número |
| Límite | Ilimitado | 1,048,576 filas por hoja |
| Caracteres de control | Sin problema | `openpyxl` lanza `IllegalCharacterError` → limpiar |
| Varias hojas | No | Sí: `datos`, `errores`, `corridas` |

**Recomendación:** si el volumen supera ~100k filas o hay escrituras muy frecuentes, usar CSV (o
Parquet/SQLite) como maestro y **exportar** a Excel al final. Para volúmenes de desarrollo y
entregables, Excel directo con la clase de abajo.

### `almacenamiento.py`: Excel con backup, append por lotes, upsert y escritura atómica

```python
import os, shutil, threading, tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

def _limpiar(v):
    return ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v


class AlmacenExcel:
    def __init__(self, cfg_alm: dict, columnas: list[str], clave: str):
        self.ruta = Path(cfg_alm["directorio"]) / cfg_alm["archivo"]
        self.hoja = cfg_alm.get("hoja", "datos")
        self.dir_bk = Path(cfg_alm.get("directorio_backups", "backups"))
        self.max_bk = cfg_alm.get("max_backups", 30)
        self.hacer_bk = cfg_alm.get("backup_antes_de_actualizar", True)
        self.flush_cada = cfg_alm.get("flush_cada", 25)
        self.columnas = columnas
        self.clave = clave
        self.lock = threading.Lock()
        self.ruta.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ backup (P4)
    def backup(self) -> Path | None:
        if not self.hacer_bk or not self.ruta.exists():
            return None
        self.dir_bk.mkdir(parents=True, exist_ok=True)
        destino = self.dir_bk / f"{self.ruta.stem}_{datetime.now():%Y%m%d_%H%M%S_%f}{self.ruta.suffix}"
        shutil.copy2(self.ruta, destino)
        log.info(f"[BACKUP] {destino.name}")
        # rotación: conservar solo los últimos N
        viejos = sorted(self.dir_bk.glob(f"{self.ruta.stem}_*{self.ruta.suffix}"))[:-self.max_bk]
        for v in viejos:
            v.unlink(missing_ok=True)
        return destino

    # ------------------------------------------------------------------ lectura
    def leer(self) -> pd.DataFrame:
        if not self.ruta.exists():
            return pd.DataFrame(columns=self.columnas)
        df = pd.read_excel(self.ruta, sheet_name=self.hoja, dtype={self.clave: str})
        for c in self.columnas:                       # columnas nuevas en el esquema
            if c not in df.columns:
                df[c] = ""
        return df[self.columnas].fillna("")

    def ids_existentes(self) -> set[str]:
        """Resume (P2). Lee solo la columna clave."""
        if not self.ruta.exists():
            return set()
        try:
            s = pd.read_excel(self.ruta, sheet_name=self.hoja, usecols=[self.clave],
                              dtype={self.clave: str})[self.clave]
            return {x.strip() for x in s.dropna().astype(str) if x.strip()}
        except Exception as e:
            log.warning(f"[RESUME] no se pudo leer {self.ruta.name}: {e}")
            return set()

    # ------------------------------------------------------------------ guardado atómico
    def _guardar_atomico(self, wb: Workbook):
        """Guarda en un temporal y lo renombra: nunca deja un .xlsx corrupto a medias.
        Si el archivo está abierto en Excel, guarda una copia alternativa y avisa."""
        fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=self.ruta.parent)
        os.close(fd)
        wb.save(tmp)
        try:
            os.replace(tmp, self.ruta)
        except PermissionError:
            alterno = self.ruta.with_name(f"{self.ruta.stem}_PENDIENTE_{datetime.now():%H%M%S}.xlsx")
            os.replace(tmp, alterno)
            log.error(f"[EXCEL] {self.ruta.name} está abierto (¿en Excel?). Guardado en {alterno.name}")

    def _abrir_o_crear(self) -> Workbook:
        if self.ruta.exists():
            wb = load_workbook(self.ruta)
            if self.hoja not in wb.sheetnames:
                ws = wb.create_sheet(self.hoja); ws.append(self.columnas)
            return wb
        wb = Workbook()
        ws = wb.active; ws.title = self.hoja
        ws.append(self.columnas)
        ws.freeze_panes = "A2"                               # encabezado fijo
        return wb

    # ------------------------------------------------------------------ AGREGAR (append por lotes)
    @contextmanager
    def sesion_escritura(self):
        """Uso:
            with almacen.sesion_escritura() as w:
                w.agregar(fila)      # desde varios threads
        Guarda cada `flush_cada` filas y al salir (incluso con excepción o Ctrl+C)."""
        self.backup()
        buffer, ids_sesion = [], set()
        ids_previos = self.ids_existentes()
        almacen = self

        class _Escritor:
            def agregar(self_, fila: dict):
                with almacen.lock:
                    k = str(fila.get(almacen.clave, "")).strip()
                    if not k or k in ids_previos or k in ids_sesion:
                        return False                       # dedupe (P2)
                    ids_sesion.add(k)
                    buffer.append(fila)
                    if len(buffer) >= almacen.flush_cada:
                        almacen._volcar(buffer)
                        buffer.clear()
                    return True
        try:
            yield _Escritor()
        finally:
            with self.lock:
                if buffer:
                    self._volcar(buffer)
                    buffer.clear()

    def _volcar(self, filas: list[dict]):
        wb = self._abrir_o_crear()
        ws = wb[self.hoja]
        for f in filas:
            ws.append([_limpiar(f.get(c, "")) for c in self.columnas])
        self._guardar_atomico(wb)
        log.info(f"[EXCEL] +{len(filas)} filas -> {self.ruta.name} (total {ws.max_row - 1})")

    # ------------------------------------------------------------------ ACTUALIZAR (upsert)
    def upsert(self, filas: list[dict], modo: str = "rellenar") -> dict:
        """Inserta filas nuevas y actualiza las existentes por clave.
        modo='rellenar'   -> solo llena celdas vacías (P6, seguro; patrón de LastKick)
        modo='sobrescribir'-> los valores nuevos no vacíos reemplazan a los viejos
        Reescribe el archivo completo (con backup previo)."""
        if not filas:
            return {"insertadas": 0, "actualizadas": 0}
        self.backup()
        df = self.leer()
        nuevo = pd.DataFrame(filas)
        for c in self.columnas:
            if c not in nuevo.columns:
                nuevo[c] = ""
        nuevo = nuevo[self.columnas].astype({self.clave: str}).fillna("")
        nuevo = nuevo.drop_duplicates(subset=[self.clave], keep="last")

        df = df.set_index(self.clave)
        nuevo = nuevo.set_index(self.clave)
        existentes = nuevo.index.intersection(df.index)
        insertar = nuevo.index.difference(df.index)

        vacio = lambda s: s.isna() | (s.astype(str).str.strip() == "")
        actualizadas = 0
        for c in nuevo.columns:
            viejo = df.loc[existentes, c]
            entrante = nuevo.loc[existentes, c]
            if modo == "rellenar":
                mascara = vacio(viejo) & ~vacio(entrante)
            else:
                mascara = ~vacio(entrante) & (viejo.astype(str) != entrante.astype(str))
            if mascara.any():
                df.loc[mascara[mascara].index, c] = entrante[mascara]
                actualizadas += int(mascara.sum())

        df = pd.concat([df, nuevo.loc[insertar]]).reset_index()[self.columnas]
        self._escribir_df(df)
        res = {"insertadas": len(insertar), "celdas_actualizadas": actualizadas,
               "filas_tocadas": len(existentes)}
        log.info(f"[EXCEL] upsert {res}")
        return res

    def _escribir_df(self, df: pd.DataFrame, hojas_extra: dict | None = None):
        fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=self.ruta.parent)
        os.close(fd)
        with pd.ExcelWriter(tmp, engine="openpyxl") as xw:
            df.map(_limpiar).to_excel(xw, sheet_name=self.hoja, index=False)
            for nombre, extra in (hojas_extra or {}).items():
                extra.to_excel(xw, sheet_name=nombre, index=False)
        try:
            os.replace(tmp, self.ruta)
        except PermissionError:
            alterno = self.ruta.with_name(f"{self.ruta.stem}_PENDIENTE_{datetime.now():%H%M%S}.xlsx")
            os.replace(tmp, alterno)
            log.error(f"[EXCEL] archivo abierto; guardado en {alterno.name}")

    # ------------------------------------------------------------------ utilidades
    def ultima_fecha_por_fuente(self, col_fuente="Fuente", col_fecha="Fecha") -> dict:
        """Para el modo incremental (sección 12)."""
        df = self.leer()
        if df.empty:
            return {}
        df[col_fecha] = pd.to_datetime(df[col_fecha], errors="coerce")
        return df.dropna(subset=[col_fecha]).groupby(col_fuente)[col_fecha].max().to_dict()
```

> `DataFrame.map` requiere pandas ≥ 2.1; en versiones anteriores usar `applymap`.

### Ejemplos de uso

```python
almacen = AlmacenExcel(cfg["almacenamiento"], COLUMNAS, CLAVE)

# 1) Agregar filas nuevas durante el scraping (append por lotes, thread-safe)
with almacen.sesion_escritura() as w:
    for fila in filas_extraidas:
        w.agregar(fila)

# 2) Actualizar filas existentes y agregar nuevas en una sola operación
almacen.upsert(filas_corregidas, modo="rellenar")       # solo llena huecos
almacen.upsert(precios_actualizados, modo="sobrescribir")  # los datos nuevos mandan

# 3) Unir varios Excel parciales (p. ej. uno por worker o por día) en el maestro
import glob
for parcial in sorted(glob.glob("output/parciales/*.xlsx")):
    almacen.upsert(pd.read_excel(parcial, dtype={CLAVE: str}).fillna("").to_dict("records"))
```

### Cuándo usar cada operación

| Situación | Operación |
|-----------|-----------|
| Scraping de ítems nuevos | `sesion_escritura()` + `agregar()` |
| Re-visitar ítems incompletos (enriquecer) | `upsert(modo="rellenar")` |
| Datos que cambian en el tiempo (precios, estados, marcadores corregidos) | `upsert(modo="sobrescribir")` — y si importa el historial, guardar además una hoja de *snapshots* con fecha |
| Consolidar archivos de varias corridas | `upsert` en bucle |

### Variante CSV (la que usa LastKick hoy)

```python
import csv, os

def append_csv(ruta, columnas, filas_iter, lock):
    nuevo = not os.path.exists(ruta) or os.path.getsize(ruta) == 0
    with open(ruta, "a", newline="", encoding="utf-8-sig") as f:   # BOM: Excel abre bien acentos
        w = csv.DictWriter(f, fieldnames=columnas, extrasaction="ignore")
        if nuevo:
            w.writeheader()
        for fila in filas_iter:
            with lock:
                w.writerow(fila)
                f.flush()
                os.fsync(f.fileno())       # durabilidad ante caídas (P3)

def leer_csv_tolerante(ruta):
    """Prueba varias codificaciones (patrón leer_csv_completo)."""
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            with open(ruta, newline="", encoding=enc) as f:
                return [{k.lstrip("\ufeff").strip(): (v or "").strip() for k, v in r.items()}
                        for r in csv.DictReader(f)]
        except UnicodeDecodeError:
            continue
    raise SystemExit(f"No se pudo decodificar {ruta}")
```

---

## 12. Modos de ejecución: histórico, incremental, enriquecer

**Hoy en LastKick:** subcomandos de `argparse` (`historico`, `incremental`, `fixtures`, `enriquecer`,
`programado`), cada uno resuelve fechas/fuentes y llama al mismo `ejecutar_scraping`.

| Modo | Qué hace | Cuándo |
|------|----------|--------|
| `historico --desde --hasta` | Rango completo de fechas. Con resume por ID. | Carga inicial, rellenar huecos grandes. |
| `incremental` | Desde la **última fecha guardada por fuente** menos una ventana de re-proceso (7 días). | Corrida diaria. |
| `enriquecer --incompletos --dias N` | Re-visita solo filas incompletas de los últimos N días y las actualiza en sitio. | Después del incremental. |
| `enriquecer --limite N` | Re-visita todo el archivo (o N filas) para añadir campos nuevos. | Cuando se agrega una columna al esquema. |
| `programado` | Bucle con la librería `schedule` (día/hora del config). | Servidor propio sin cron. |

### Incremental con ventana por fuente

```python
from datetime import datetime, timedelta

def modo_incremental(args, cfg, almacen, fuentes, fecha_default):
    ventana = cfg["incremental"]["ventana_reprocesar_dias"]
    ultimas = almacen.ultima_fecha_por_fuente()
    fi = {f["codigo"]: (ultimas[f["codigo"]] - timedelta(days=ventana))
                       if f["codigo"] in ultimas else fecha_default
          for f in fuentes}
    ff = datetime.now()
    return ejecutar(fuentes, fi, ff, cfg, http, almacen, dbg)
```

Por qué **por fuente** y no una fecha global: en LastKick una liga "rápida" empujaba la fecha
máxima global y la ventana de una liga "lenta" quedaba fuera de rango → 15 partidos nunca se
re-scrapearon. Por qué **ventana de re-proceso**: las fuentes corrigen datos días después
(resultados, precios, estados); el resume por ID evita duplicar, y el modo enriquecer corrige.

> Si el ítem ya está guardado, el incremental **no** lo vuelve a pedir (Fase 1 filtra por ID). Las
> correcciones tardías de ítems ya guardados las cubre `enriquecer`/`upsert`. Si en tu dominio los
> datos cambian con frecuencia (precios), usar `upsert(modo="sobrescribir")` para esa ventana.

### Enriquecer incompletos

```python
def modo_enriquecer_incompletos(dias, almacen, http, dbg):
    df = almacen.leer()
    corte = pd.Timestamp.now() - pd.Timedelta(days=dias)
    fechas = pd.to_datetime(df["Fecha"], errors="coerce")
    objetivo = df[(fechas >= corte) & df.apply(lambda r: fila_incompleta(r.to_dict()), axis=1)]
    log.info(f"ENRIQUECER: {len(objetivo)}/{len(df)} filas incompletas en {dias} días")
    if objetivo.empty:
        return
    corregidas = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(procesar_item, {"id": r["ID"], "fecha": r["Fecha"]}, http, dbg)
                for r in objetivo.to_dict("records")]
        for fut in as_completed(futs):
            try:
                corregidas.append(fut.result())
            except Exception as e:
                log.error(f"[ENRIQUECER] {e}")
    almacen.upsert(corregidas, modo="rellenar")
```

**Lección clave (bug real):** el re-proceso debe volver a extraer **exactamente el campo que marcó
la fila como incompleta**. En LastKick `enriquecer_fila` rellenaba goleadores y stats pero no el
marcador, que era lo que faltaba → la fila nunca salía de "incompleta" y miles de evaluaciones
quedaron pendientes durante meses.

### CLI

```python
import argparse, signal

def build_parser():
    p = argparse.ArgumentParser(description="Scraper estándar")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--debug", action="store_true", help="Imprime filas y códigos HTTP")
    sub = p.add_subparsers(dest="modo")
    h = sub.add_parser("historico"); h.add_argument("--fuente"); h.add_argument("--desde"); h.add_argument("--hasta")
    i = sub.add_parser("incremental"); i.add_argument("--fuente")
    e = sub.add_parser("enriquecer"); e.add_argument("--incompletos", action="store_true")
    e.add_argument("--dias", type=int, default=10); e.add_argument("--limite", type=int, default=0)
    sub.add_parser("probar-url").add_argument("url")   # depurar un extractor contra una sola URL
    return p
```

El subcomando **`probar-url`** es muy útil en la fase de pulido: descarga una URL, ejecuta todos
los extractores y imprime el dict resultante + campos vacíos, sin tocar el Excel.

---

## 13. Reporte de corrida e interrupción segura

**Hoy en LastKick:**
- `generar_reporte` escribe `logs/reporte_YYYYMMDD_HHMMSS.json` (nuevos, errores, tiempo, conteo por
  liga, primeros 20 errores) y un resumen en pantalla.
- `_handler_sigint` captura Ctrl+C e imprime fase, filas guardadas, última fecha y el comando exacto
  para continuar.

### Reporte estándar (incluye códigos HTTP y proxies)

```python
import json

def generar_reporte(guardadas, errores, t0, cfg, monitor: StatusMonitor, proxies: ProxyPool | None):
    por_fuente = {}
    for f in guardadas:
        por_fuente[f.get("Fuente", "?")] = por_fuente.get(f.get("Fuente", "?"), 0) + 1
    incompletas = sum(1 for f in guardadas if fila_incompleta(f))
    rep = {
        "timestamp": datetime.now().isoformat(),
        "nuevas": len(guardadas),
        "incompletas": incompletas,
        "errores": len(errores),
        "tiempo_seg": round(time.time() - t0, 1),
        "por_fuente": por_fuente,
        "http": monitor.resumen(),
        "proxies": proxies.stats if proxies else None,
        "detalle_errores": errores[:20],
    }
    os.makedirs(cfg["logs"]["directorio"], exist_ok=True)
    ruta = os.path.join(cfg["logs"]["directorio"], f"reporte_{datetime.now():%Y%m%d_%H%M%S}.json")
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=2, ensure_ascii=False)
    log.info("=" * 60)
    log.info(f"REPORTE | nuevas {len(guardadas)} | incompletas {incompletas} | "
             f"errores {len(errores)} | {rep['tiempo_seg']/60:.1f} min")
    for k, n in sorted(por_fuente.items()):
        log.info(f"   {k:<28} {n}")
    if guardadas and incompletas / len(guardadas) > 0.2:
        log.error(f"[ALERTA] {100*incompletas/len(guardadas):.0f}% de filas incompletas: "
                  "¿cambió el HTML del sitio?")
    log.info("=" * 60)
    return rep
```

### Interrupción segura

```python
import sys

ESTADO = {"fase": "inicio", "guardadas": 0, "ultima_fecha": ""}

def _sigint(sig, frame):
    print("\n" + "!" * 70)
    print(f"INTERRUPCIÓN | fase: {ESTADO['fase']} | guardadas: {ESTADO['guardadas']}")
    if ESTADO["ultima_fecha"]:
        print(f"Para continuar: python pipeline.py historico --desde {ESTADO['ultima_fecha']}")
    print("El resume por ID evita duplicados al re-ejecutar.")
    print("!" * 70)
    sys.exit(0)        # SystemExit -> se ejecutan los `finally` (el buffer de Excel se vuelca)

signal.signal(signal.SIGINT, _sigint)
```

---

## 14. Carga a base de datos (opcional)

**Hoy en LastKick:** `ClienteSupabase` hace **upsert por lotes** vía REST (`Prefer:
resolution=merge-duplicates`), con reintentos y backoff exponencial; un mapeador `_mapear` convierte
la fila de texto del CSV en tipos de BD (int, fecha ISO, `None`). El CSV sigue siendo el respaldo.

Patrón reutilizable para cualquier destino (PostgreSQL, Supabase, API propia):

```python
def upsert_por_lotes(filas, enviar_lote, mapear, tam_lote=100, intentos=3, backoff=2.0):
    """enviar_lote(lote) -> bool. Devuelve filas confirmadas."""
    total = 0
    for i in range(0, len(filas), tam_lote):
        lote = [mapear(f) for f in filas[i:i + tam_lote]]
        for n in range(1, intentos + 1):
            try:
                if enviar_lote(lote):
                    total += len(lote)
                    break
            except Exception as e:
                log.error(f"[BD] lote {i//tam_lote} intento {n}/{intentos}: {e}")
            time.sleep(backoff * 2 ** (n - 1))
        else:
            log.error(f"[BD] lote {i//tam_lote} PERDIDO ({len(lote)} filas) - quedan en el Excel")
    log.info(f"[BD] {total}/{len(filas)} filas confirmadas")
    return total
```

Lecciones: convertir fechas a ISO antes de enviar (una fecha `21/07/2026` interpretada como MDY
tumbó lotes enteros); si la tabla usa un ID sintético, declarar explícitamente la columna de
conflicto (`on_conflict=...`) o un duplicado hace fallar **todo el lote**; deduplicar dentro del lote.

---

## 15. Tests mínimos obligatorios

En LastKick cada bug de extracción se fijó con un test que usa **HTML real guardado** (sin red).

```python
# tests/test_extractores.py
from pathlib import Path
from bs4 import BeautifulSoup
import extractores as ex

FIX = Path(__file__).parent / "fixtures_html"

def soup(nombre):
    return BeautifulSoup((FIX / nombre).read_text(encoding="utf-8"), "lxml")

def test_listado_extrae_ids_unicos():
    items = ex.extraer_listado(soup("listado_2026-12-01.html"), "20261201")
    ids = [i["id"] for i in items]
    assert len(ids) == len(set(ids)) and len(ids) > 0

def test_detalle_layout_nuevo():
    s = soup("detalle_layout_b.html")
    assert ex.extraer_titulo(s) == "Texto esperado verificado a mano"

def test_vacio_no_es_cero():
    from esquema import normalizar_fila
    assert normalizar_fila({"ID": "1", "Precio": ""})["Precio"] == ""

def test_upsert_rellenar_no_sobrescribe(tmp_path):
    from almacenamiento import AlmacenExcel
    cfg = {"directorio": str(tmp_path), "archivo": "t.xlsx", "directorio_backups": str(tmp_path / "bk")}
    a = AlmacenExcel(cfg, ["ID", "A", "B"], "ID")
    a.upsert([{"ID": "1", "A": "x", "B": ""}])
    a.upsert([{"ID": "1", "A": "y", "B": "z"}], modo="rellenar")
    fila = a.leer().iloc[0]
    assert fila["A"] == "x" and fila["B"] == "z"
```

Checklist de tests: un fixture HTML **por layout conocido**; un test por cada bug corregido
(con la fecha y la causa en el docstring); tests de resume/dedupe; tests de las ventanas de fechas.

---

## 16. Automatización (cron / CI)

**Hoy en LastKick:** GitHub Actions (`pipeline-diario.yml`) a las 03:00 CDMX:
1. `incremental --liga Todas` (timeout 90 min);
2. `enriquecer --incompletos --dias 10` en un job aparte (para no compartir timeout);
3. `fixtures` (calendario futuro);
4. commit + push del CSV, backups y logs con reintento de `git push`; los logs se suben también como
   *artifact*.

Recomendaciones generalizadas:
- Separar **extraer** y **corregir** en pasos distintos con su propio timeout.
- Guardar logs y reportes como artefactos de cada corrida.
- Fallar el job (exit ≠ 0) cuando el reporte tenga alertas críticas (0 filas donde se esperaban,
  >20% incompletas, >30% 403) — así el fallo silencioso se vuelve visible (P9).
- Para fechas de "hoy", usar la **zona horaria del negocio**, no la del servidor (los runners corren
  en UTC: en LastKick "hoy" se adelantaba hasta 6 h).
- Recordar que un commit local no es un despliegue: el workflow debe hacer `push`.

---

## 17. Checklist para arrancar un proyecto nuevo

**Fase A — Reconocimiento (sin código)**
- [ ] Revisar `robots.txt` y términos de uso del sitio.
- [ ] Abrir DevTools → Network: ¿hay una API JSON interna? Si sí, preferirla.
- [ ] Identificar: página de **listado** (qué parámetro varía: fecha, página, categoría) y página de **detalle** (patrón del ID en la URL).
- [ ] Guardar 3–5 HTML reales de cada tipo en `tests/fixtures_html/` (incluir casos raros: vacío, sin datos, layout viejo).
- [ ] Definir `COLUMNAS`, `CLAVE`, `CRITICOS` en `esquema.py`.

**Fase B — Desarrollo de extractores (modo debug)**
- [ ] `proxies.habilitado: false`, `concurrencia` en 1–2, `debug.activo: true`.
- [ ] Usar `probar-url` sobre cada fixture hasta que el dict salga completo.
- [ ] Correr `historico` sobre un rango corto (1 semana) y revisar la **tabla de cobertura por campo**.
- [ ] Revisar el resumen de `StatusMonitor`: ¿qué códigos aparecen? ¿hay 202/403/429?
- [ ] Abrir el Excel resultante y verificar a mano 10 filas contra la web.
- [ ] Escribir los tests de la sección 15.

**Fase C — Endurecimiento**
- [ ] Activar proxies y rotación de UA; ajustar `url_validacion` y `texto_validacion`.
- [ ] Subir workers gradualmente vigilando 429/403.
- [ ] Probar Ctrl+C a mitad de corrida y re-ejecutar: no debe duplicar ni perder filas.
- [ ] Probar con el Excel abierto en Excel: debe avisar y guardar copia `_PENDIENTE_`.
- [ ] Implementar `incremental` y `enriquecer --incompletos`.

**Fase D — Producción**
- [ ] `debug.activo: false`, logs en INFO.
- [ ] Programar (cron/CI) con alertas que fallen el job.
- [ ] Si el volumen crece: maestro en CSV/Parquet/BD y Excel solo como exportación.

---

## 18. Lecciones aprendidas en LastKick (anti-patrones)

Cada una de estas costó datos reales en producción y está documentada en el código:

| Anti-patrón | Consecuencia observada | Regla |
|-------------|------------------------|-------|
| Confiar en el `charset` de la respuesta vía proxy | Nombres con *mojibake* (`Ã©`) | Forzar el encoding conocido del sitio. |
| Año final hardcodeado en el generador de fechas | 10 ligas sin datos nuevos, sin error | Calcular rangos relativos a hoy. |
| Fecha máxima global para el incremental | Huecos permanentes en fuentes lentas | Ventana por fuente. |
| Tomar la fecha de la URL en una página multi-día | Ítems con fecha equivocada | Fecha del bloque, URL solo como respaldo. |
| Suponer que una clase CSS significa lo mismo en otro layout (`away`) | Local/visitante invertidos | Verificar semántica contra datos conocidos al añadir un layout. |
| `find_all` recursivo sobre nodos anidados | Valores duplicados (`10'P,10'P`) | Deduplicar por texto/clave dentro de la página. |
| Re-procesar una fila sin re-extraer el campo faltante | Filas "incompletas" para siempre | El enriquecedor debe cubrir todos los `CRITICOS`. |
| Rutas relativas al `cwd` | Carpetas `output/` fantasma | Anclar al script. |
| Escanear años/ediciones sin datos | Timeouts en CI | Rangos desde que existe la fuente; marcar fuentes agotadas. |
| `datetime.now()` del servidor como "hoy" | Estados y fechas adelantados de noche | Zona horaria del negocio. |
| Lote entero a BD falla por una fila duplicada | Cientos de filas perdidas | `on_conflict` explícito + dedupe previo. |
| Guardar 0 cuando no hay dato | Imposible distinguir "falló" de "fue cero" | Vacío ≠ 0 (P1). |

---

### Diferencias entre este estándar y la implementación actual de LastKick

Para que quede claro qué es descripción y qué es propuesta:

| Componente | LastKick hoy | Este estándar |
|------------|--------------|---------------|
| User-Agent | Un perfil fijo (Chrome 144 / Windows) + cookies de región | `UserAgentPool` con perfiles coherentes y modos de rotación |
| Códigos HTTP | 200 OK; 202 y demás → descartar proxy en silencio | `StatusMonitor` con conteo, umbrales, ejemplos y resumen en el reporte; tratamiento específico de 400/404/429/5xx |
| Detección de bloqueo con 200 | Solo en la validación de proxies | También en cada request (`PAGINA_BLOQUEO` / marcador) |
| Debug | `print`/`log` con prefijos | `Debugger` con muestra de filas, HTML de fallos y tabla de cobertura; subcomando `probar-url` |
| Almacenamiento temporal | CSV UTF-8-BOM con append + reescritura por ID | `AlmacenExcel` (append por lotes, upsert rellenar/sobrescribir, escritura atómica, rotación de backups); CSV como variante |
| Delay | Fijo, 1 s | Fijo + jitter, backoff por 429/5xx |
