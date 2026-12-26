"""Infraestructura reutilizable: configuracion, log, UA, proxies, status codes, HTTP y debug."""
import hashlib
import json
import logging
import logging.handlers
import random
import re
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlsplit

import requests
import yaml

RAIZ = Path(__file__).resolve().parents[1]
log = logging.getLogger("scraper")


def anclar(ruta) -> Path:
    p = Path(ruta)
    return p if p.is_absolute() else RAIZ / p


def cargar_config(ruta="config.yaml") -> dict:
    with open(anclar(ruta), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    for seccion, clave in [("almacenamiento", "plantilla"), ("almacenamiento", "directorio"),
                           ("almacenamiento", "directorio_backups"), ("logs", "directorio"),
                           ("debug", "directorio_html")]:
        cfg[seccion][clave] = str(anclar(cfg[seccion][clave]))
    return cfg


def configurar_logger(dir_logs, nivel="INFO"):
    if log.handlers:
        return log
    Path(dir_logs).mkdir(parents=True, exist_ok=True)
    log.setLevel(getattr(logging, nivel, logging.INFO))
    fh = logging.handlers.RotatingFileHandler(
        Path(dir_logs) / "scraper.log", maxBytes=10 * 1024 * 1024, backupCount=30, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s"))
    ch = logging.StreamHandler()
    ch.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(fh)
    log.addHandler(ch)
    return log


# ---------------------------------------------------------------- identidad del cliente
def _chrome(plataforma, so, marca="Google Chrome", sufijo=""):
    return {
        "User-Agent": f"Mozilla/5.0 ({so}) AppleWebKit/537.36 (KHTML, like Gecko) "
                      f"Chrome/144.0.0.0 Safari/537.36{sufijo}",
        "Sec-Ch-Ua": f'"Chromium";v="144", "{marca}";v="144", "Not?A_Brand";v="24"',
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": f'"{plataforma}"',
    }


PERFILES_NAVEGADOR = [
    _chrome("Windows", "Windows NT 10.0; Win64; x64"),
    _chrome("macOS", "Macintosh; Intel Mac OS X 10_15_7"),
    {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:135.0) Gecko/20100101 Firefox/135.0"},
    _chrome("Windows", "Windows NT 10.0; Win64; x64", "Microsoft Edge", " Edg/144.0.0.0"),
]

HEADERS_BASE = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate",      # sin 'br': requiere el paquete brotli
    "Upgrade-Insecure-Requests": "1",
}


class UserAgentPool:
    def __init__(self, modo="fijo"):
        self.modo = modo
        self._por_clave = {}
        self._lock = threading.Lock()

    def headers(self, clave=None) -> dict:
        if self.modo == "fijo":
            perfil = PERFILES_NAVEGADOR[0]
        elif self.modo == "por_sesion" and clave:
            with self._lock:
                perfil = self._por_clave.setdefault(clave, random.choice(PERFILES_NAVEGADOR))
        else:
            perfil = random.choice(PERFILES_NAVEGADOR)
        return {**HEADERS_BASE, **perfil}


# ---------------------------------------------------------------- proxies
class ProxyPool:
    PATRON = re.compile(r"^(https?|socks5)://[\w.\-]+:\d+$")

    def __init__(self, cfg, uas: UserAgentPool):
        self.cfg, self.uas = cfg, uas
        self.validos, self.idx, self.ultimo = [], 0, 0.0
        self.lock, self.refresh_lock = threading.Lock(), threading.Lock()
        self.stats = {"exitos": 0, "fallos": 0, "descartados": 0, "refrescos": 0, "pausas": 0}
        self.seguidos, self.pausa_hasta = 0, 0.0

    def _descargar(self):
        try:
            r = requests.get(self.cfg["fuente"], timeout=20)
            r.raise_for_status()
            return [x.strip() for x in r.text.splitlines() if self.PATRON.match(x.strip())]
        except requests.RequestException as e:
            log.warning(f"[PROXY] error descargando lista: {e}")
            return []

    def _validar(self, proxy):
        try:
            r = requests.get(self.cfg["url_validacion"], headers=self.uas.headers(proxy),
                             proxies={"http": proxy, "https": proxy},
                             timeout=self.cfg["timeout_validacion"])
            return r.status_code == 200 and all(m in r.text for m in self.cfg["texto_validacion"])
        except requests.RequestException:
            return False

    def refrescar(self, forzar=False):
        ttl = self.cfg["refresco_minutos"] * 60
        vigente = lambda: self.validos and time.time() - self.ultimo < ttl
        if not forzar and (vigente() or time.time() - self.ultimo < 60):
            return
        with self.refresh_lock:
            if not forzar and (vigente() or time.time() - self.ultimo < 60):
                return
            candidatos = self._descargar()
            random.shuffle(candidatos)
            candidatos = candidatos[: self.cfg["max_candidatos"]]
            nuevos = []
            with ThreadPoolExecutor(max_workers=self.cfg["validadores"]) as ex:
                futs = {ex.submit(self._validar, p): p for p in candidatos}
                for f in as_completed(futs):
                    if f.result():
                        nuevos.append(futs[f])
                        if len(nuevos) >= self.cfg["objetivo"]:
                            for pendiente in futs:
                                pendiente.cancel()
                            break
            with self.lock:
                self.validos, self.idx, self.ultimo = nuevos, 0, time.time()
                self.stats["refrescos"] += 1
            log.info(f"[PROXY] {len(nuevos)}/{len(candidatos)} funcionales")
            if not nuevos:
                log.error("[PROXY] ALERTA: 0 proxies validos -> se usara conexion directa")

    def pausado(self):
        return time.time() < self.pausa_hasta

    def resultado(self, exito):
        """Tras varios fallos seguidos deja de usar proxies un rato, para no frenar la corrida."""
        with self.lock:
            self.stats["exitos" if exito else "fallos"] += 1
            self.seguidos = 0 if exito else self.seguidos + 1
            if self.seguidos < self.cfg["fallos_para_pausar"]:
                return
            self.seguidos, self.pausa_hasta = 0, time.time() + self.cfg["refresco_minutos"] * 60
            self.stats["pausas"] += 1
        log.warning(f"[PROXY] {self.cfg['fallos_para_pausar']} fallos seguidos: conexion directa "
                    f"durante {self.cfg['refresco_minutos']} min")

    def obtener(self):
        with self.lock:
            if not self.validos:
                return None
            self.idx += 1
            return self.validos[self.idx % len(self.validos)]

    def descartar(self, proxy):
        with self.lock:
            if proxy in self.validos:
                self.validos.remove(proxy)
                self.stats["descartados"] += 1


# ---------------------------------------------------------------- robots.txt
def reglas_robots(texto: str) -> list[tuple[bool, str]]:
    """Reglas del grupo 'User-agent: *' como (permitido, patron)."""
    reglas, aplica, en_agentes = [], False, False
    for linea in texto.splitlines():
        campo, _, valor = linea.split("#")[0].partition(":")
        campo, valor = campo.strip().lower(), valor.strip()
        if campo == "user-agent":
            aplica = (aplica and en_agentes) or valor == "*"
            en_agentes = True
            continue
        if campo:
            en_agentes = False
        if aplica and campo in ("allow", "disallow") and valor:
            reglas.append((campo == "allow", valor))
    return reglas


def permitido(reglas, ruta: str) -> bool:
    """Gana el patron mas largo que coincida (admite * y $)."""
    mejor = (0, True)
    for allow, patron in reglas:
        regex = re.escape(patron).replace(r"\*", ".*")
        if regex.endswith(r"\$"):
            regex = regex[:-2] + "$"
        if re.match(regex, ruta):
            mejor = max(mejor, (len(patron), allow))
    return mejor[1]


# ---------------------------------------------------------------- status codes
class StatusMonitor:
    UMBRALES = {"403": 0.30, "429": 0.05, "5xx": 0.20, "bloqueo": 0.10, "excepcion": 0.50}

    def __init__(self):
        self.conteo, self.ejemplos = Counter(), defaultdict(list)
        self.alertadas, self.total = set(), 0
        self.lock = threading.Lock()

    def registrar(self, url, codigo, detalle=""):
        codigo = str(codigo)
        grupo = "5xx" if codigo.isdigit() and codigo.startswith("5") else codigo
        log.info(f"   [HTTP {codigo}] {url} {detalle}")
        with self.lock:
            self.total += 1
            self.conteo[grupo] += 1
            if len(self.ejemplos[grupo]) < 5:
                self.ejemplos[grupo].append(url)
            n, total = self.conteo[grupo], self.total
        umbral = self.UMBRALES.get(grupo)
        if umbral and total >= 20 and n / total >= umbral and grupo not in self.alertadas:
            self.alertadas.add(grupo)
            log.error(f"[ALERTA HTTP] '{grupo}' en {n}/{total} respuestas")

    def resumen(self) -> dict:
        log.info(f"[HTTP] {self.total} eventos: " +
                 (", ".join(f"{k}={v}" for k, v in sorted(self.conteo.items())) or "ninguno"))
        return {"total": self.total, "por_codigo": dict(self.conteo), "ejemplos": dict(self.ejemplos)}


# ---------------------------------------------------------------- cliente HTTP
PAGINA_BLOQUEO = ("access denied", "are you a robot", "cf-chl", "<title>just a moment",
                  "<title>verifique su navegador")


class HttpClient:
    NO_REINTENTAR = {400, 404, 410}

    def __init__(self, cfg, uas, monitor, proxies=None):
        self.cfg, self.uas, self.monitor, self.proxies = cfg, uas, monitor, proxies
        self._ultima, self._locks, self._robots = {}, defaultdict(threading.Lock), {}

    def _esperar_turno(self, dominio, delay):
        with self._locks[dominio]:
            jitter = random.uniform(0, self.cfg.get("jitter", 0))
            falta = self._ultima.get(dominio, 0) + delay + jitter - time.time()
            if falta > 0:
                time.sleep(falta)
            self._ultima[dominio] = time.time()

    def robots_permite(self, url) -> bool:
        p = urlsplit(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self._robots:
            try:
                r = requests.get(base + "/robots.txt", headers=self.uas.headers(), timeout=20)
                es_texto = r.status_code == 200 and "<html" not in r.text[:500].lower()
                self._robots[base] = reglas_robots(r.text) if es_texto else []
            except requests.RequestException as e:
                log.warning(f"[ROBOTS] no se pudo leer {base}/robots.txt: {type(e).__name__}")
                self._robots[base] = []
        return permitido(self._robots[base], p.path + (f"?{p.query}" if p.query else ""))

    def get(self, url, delay=None) -> str | None:
        delay = delay or self.cfg["delay_entre_requests"]
        dominio = urlsplit(url).netloc
        usar_proxy = bool(self.proxies) and not self.proxies.pausado()
        if usar_proxy:
            self.proxies.refrescar()
        for intento in range(1, self.cfg["max_reintentos"] + 1):
            # solo el primer intento usa proxy; los reintentos van directos
            proxy = self.proxies.obtener() if usar_proxy and intento == 1 else None
            self._esperar_turno(dominio, delay)
            try:
                r = requests.get(url, headers=self.uas.headers(proxy), timeout=(self.proxies.cfg["timeout_conexion"], self.cfg["timeout"]) if proxy
                                 else self.cfg["timeout"],
                                 proxies={"http": proxy, "https": proxy} if proxy else None)
            except requests.RequestException as e:
                self.monitor.registrar(url, "excepcion", f"{type(e).__name__} (intento {intento})")
                if proxy:
                    self.proxies.descartar(proxy)
                    self.proxies.resultado(False)
                continue
            codigo = r.status_code
            if codigo == 200:
                tipo = r.headers.get("Content-Type", "").lower()
                if "charset" not in tipo:
                    r.encoding = "utf-8" if "json" in tipo else r.apparent_encoding
                if any(m in r.text[:5000].lower() for m in PAGINA_BLOQUEO):
                    self.monitor.registrar(url, "bloqueo", "200 con verificacion anti-bot o bloqueo")
                    return None                 # no se resuelve ni se repite, tampoco con otra IP
                else:
                    self.monitor.registrar(url, 200, f"({len(r.content) / 1024:.0f} KB)"
                                           + (" via proxy" if proxy else ""))
                    if proxy:
                        self.proxies.resultado(True)
                    return r.text
            else:
                self.monitor.registrar(url, codigo, f"(intento {intento})")
                if codigo in self.NO_REINTENTAR:
                    return None
                if codigo == 429:
                    espera = r.headers.get("Retry-After", "")
                    time.sleep(min(int(espera) if espera.isdigit() else 2 ** intento, 60))
                elif codigo >= 500:
                    time.sleep(2 ** intento)
            if proxy:
                self.proxies.descartar(proxy)
        return None


# ---------------------------------------------------------------- debug
class Debugger:
    """Imprime cada fila extraida, guarda HTML y calcula la cobertura por campo."""

    def __init__(self, cfg):
        self.cfg, self.vacios, self.lock = cfg, Counter(), threading.Lock()

    def guardar_html(self, url, html):
        if not (self.cfg["guardar_html"] and html):
            return None
        carpeta = Path(self.cfg["directorio_html"])
        carpeta.mkdir(parents=True, exist_ok=True)
        dominio = urlsplit(url).netloc.removeprefix("www.").split(".")[0]
        ruta = carpeta / f"{dominio}_{hashlib.md5(url.encode()).hexdigest()[:10]}.html"
        ruta.write_text(html, encoding="utf-8")
        return ruta

    def inspeccionar(self, url, fila):
        vacios = [k for k, v in fila.items() if v in ("", None)]
        with self.lock:
            self.vacios.update(vacios)
            if self.cfg["activo"]:
                print("-" * 70)
                print(f"[DEBUG] {url}")
                corta = {k: f"{v[:300]}… [{len(v)} caracteres]" if isinstance(v, str) and len(v) > 320 else v
                         for k, v in fila.items()}
                print(json.dumps(corta, ensure_ascii=False, indent=2, default=str))
                print(f"[DEBUG] vacios: {', '.join(vacios) or 'ninguno'}")

    def resumen(self, total):
        if total:
            log.info("[DEBUG] Cobertura por campo (% lleno):")
            for campo, n in self.vacios.most_common():
                log.info(f"   {campo:<24} {100 * (1 - n / total):5.1f}%")
