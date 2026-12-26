"""Cliente REST minimo de Supabase (Auth + PostgREST), sin dependencias extra."""
import requests

PAGINA = 1000          # tope de filas por respuesta de PostgREST
TIMEOUT = 60


class SupabaseError(RuntimeError):
    pass


def _revisar(r):
    if r.status_code >= 400:
        raise SupabaseError(f"{r.status_code}: {r.text[:300]}")
    return r.json() if r.content else []


def iniciar_sesion(url, anon_key, email, password):
    r = requests.post(f"{url}/auth/v1/token?grant_type=password", headers={"apikey": anon_key},
                      json={"email": email, "password": password}, timeout=TIMEOUT)
    return _revisar(r)


def renovar_sesion(url, anon_key, refresh_token):
    r = requests.post(f"{url}/auth/v1/token?grant_type=refresh_token", headers={"apikey": anon_key},
                      json={"refresh_token": refresh_token}, timeout=TIMEOUT)
    return _revisar(r)


class Tablas:
    def __init__(self, url, api_key, token=None):
        self.base = f"{url.rstrip('/')}/rest/v1"
        self.headers = {"apikey": api_key}
        # Las claves sb_publishable_ y sb_secret_ no son JWT: solo viajan en "apikey".
        # Las heredadas (anon, service_role) si lo son y van tambien en Authorization.
        if token or not api_key.startswith("sb_"):
            self.headers["Authorization"] = f"Bearer {token or api_key}"

    def leer(self, tabla, orden, columnas="*"):
        filas, desde = [], 0
        while True:
            lote = _revisar(requests.get(
                f"{self.base}/{tabla}", headers=self.headers, timeout=TIMEOUT,
                params={"select": columnas, "order": orden, "limit": PAGINA, "offset": desde}))
            filas += lote
            if len(lote) < PAGINA:
                return filas
            desde += PAGINA

    def upsert(self, tabla, filas, conflicto, devolver=False, lote=200, ignorar=False):
        prefer = f"resolution={'ignore' if ignorar else 'merge'}-duplicates," + ("return=representation" if devolver else "return=minimal")
        salida = []
        for i in range(0, len(filas), lote):
            salida += _revisar(requests.post(
                f"{self.base}/{tabla}", params={"on_conflict": conflicto}, json=filas[i:i + lote],
                headers={**self.headers, "Prefer": prefer}, timeout=TIMEOUT))
        return salida

    def rpc(self, funcion, datos):
        _revisar(requests.post(f"{self.base}/rpc/{funcion}", json=datos, headers=self.headers, timeout=TIMEOUT))

    def borrar(self, tabla, filtro):
        _revisar(requests.delete(f"{self.base}/{tabla}", params=filtro, headers=self.headers, timeout=TIMEOUT))
