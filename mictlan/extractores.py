"""Parsers. Lo unico que cambia entre sitios vive aqui (y en config.yaml -> fuentes).

Cada extractor de detalle recibe (url, obtener), donde obtener(url) devuelve el texto de la
respuesta o None, y regresa {columna: valor crudo}. Lo no publicado se omite (vacio, nunca 0).
"""
import json
import re
from urllib.parse import parse_qsl, urlencode, urldefrag, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup


# ---------------------------------------------------------------- listado (paginacion horizontal)
def extraer_links(html, url_base, selector) -> list[str]:
    """Links objetivo dentro del contenedor definido por `selector`, absolutos y sin duplicados."""
    if not selector:
        return []
    soup = BeautifulSoup(html, "lxml")
    links = [urldefrag(urljoin(url_base, a["href"]))[0]
             for a in soup.select(selector) if a.get("href") and not a["href"].startswith("#")]
    return list(dict.fromkeys(links))


def links_desde_api(texto, campo_id, plantilla) -> list[str]:
    """Links de detalle a partir de la lista JSON que alimenta la tabla del sitio."""
    ids = (fila.get(campo_id) for fila in json.loads(texto))
    return list(dict.fromkeys(plantilla.format(id=i) for i in ids if i not in (None, "")))


def url_de_pagina(url, parametro, numero) -> str:
    if numero == 1:
        return url
    p = urlsplit(url)
    query = dict(parse_qsl(p.query))
    query[parametro] = numero
    return urlunsplit(p._replace(query=urlencode(query)))


# ---------------------------------------------------------------- utilidades de detalle
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]


def texto_html(fragmento) -> str:
    """HTML a texto, con un salto de linea por parrafo, elemento de lista o fila."""
    if not fragmento:
        return ""
    soup = BeautifulSoup(str(fragmento), "lxml")
    for n in soup.find_all(["br", "p", "li", "tr", "div", "h3", "h4"]):
        n.append("\n")
    for n in soup.find_all(["td", "th"]):
        n.append(" ")
    lineas = (re.sub(r"[\s\xa0\u200b]+", " ", x).strip() for x in soup.get_text().split("\n"))
    return "\n".join(x for x in lineas if x)


def numero(v):
    try:
        return float(str(v).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None


def ocupacion(etiqueta):
    """'DOBLE / TRIPLE', 'habitacion SGL'... -> categoria del esquema (la primera que aplique)."""
    e = (etiqueta or "").lower()
    for categoria, marcas in (("doble", ("doble", "dbl")), ("triple", ("triple", "tpl")),
                              ("sencilla", ("sencill", "sgl")), ("cuádruple", ("cuádrupl", "cuadrupl", "cpl"))):
        if any(m in e for m in marcas):
            return categoria
    return "no especificado"


def vuelo_internacional(incluye, no_incluye):
    """Solo afirma 'si' o 'no' cuando las listas lo dicen; en otro caso, 'no especificado'."""
    vuelo = r"(?:vuelo|boleto de avi[oó]n|a[eé]reo)"
    destino = r"(?:internacional|m[eé]xico)"
    patron = re.compile(rf"{vuelo}[^\n]*{destino}|{destino}[^\n]*{vuelo}", re.I)
    if any(patron.search(x) and not re.search("impuesto", x, re.I) for x in no_incluye.split("\n")):
        return "no"
    if patron.search(incluye):
        return "sí"
    return "no especificado"


def payload_next(html) -> str:
    """Datos que las paginas Next.js envian en self.__next_f.push([1, "..."])."""
    trozos = re.findall(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', html)
    return "".join(json.loads(t) for t in trozos)


def resolver(payload, valor):
    """Sustituye una referencia "$23" por su bloque '23:T<bytes en hex>,<texto>'."""
    if not (isinstance(valor, str) and re.fullmatch(r"\$[0-9a-f]+", valor)):
        return valor
    m = re.search(rf"(?<![0-9a-f]){valor[1:]}:T([0-9a-f]+),", payload)
    if not m:
        return ""
    return payload[m.end():].encode()[:int(m.group(1), 16)].decode("utf-8", "ignore")


def filas_tabla(html):
    soup = BeautifulSoup(str(html or ""), "lxml")
    return [[c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])] for tr in soup.find_all("tr")]


def hoteles_de_tabla(html) -> list[str]:
    """'Ciudad: Hotel' segun las columnas del encabezado (tolera celdas combinadas a la izquierda)."""
    encabezado, hoteles = None, []
    for celdas in filas_tabla(html):
        nombres = [c.lower() for c in celdas]
        if "ciudad" in nombres:                     # variante: "HOTELES VERSION CLASICA | CIUDAD"
            nombres = ["hotel" if n.startswith("hotel") else n for n in nombres]
        if "hotel" in nombres:
            encabezado = nombres
            continue
        if not encabezado:
            continue
        corrimiento = len(encabezado) - len(celdas)
        valor = {}
        for campo in ("ciudad", "hotel"):
            i = encabezado.index(campo) - corrimiento if campo in encabezado else -1
            valor[campo] = celdas[i] if 0 <= i < len(celdas) else ""
        if valor["hotel"]:
            hoteles.append(": ".join(x for x in (valor["ciudad"], valor["hotel"]) if x))
    return hoteles


def base_de_tabla(html, precio) -> str:
    """Ocupacion del importe igual al precio 'desde': encabezado de su columna o etiqueta de su fila."""
    filas = [[re.sub(r"(\d),\s+(\d{3})", r"\1,\2", c) for c in f] for f in filas_tabla(html)]   # "$3, 099"
    for i, celdas in enumerate(filas):
        for j, celda in enumerate(celdas):
            if numero(celda) != precio:
                continue
            desde_derecha = len(celdas) - j
            for previa in reversed(filas[:i]):
                if len(previa) >= desde_derecha and ocupacion(previa[-desde_derecha]) != "no especificado":
                    return ocupacion(previa[-desde_derecha])
    for celdas in filas:                                # tabla vertical: "Doble | $ 1599"
        for j, celda in enumerate(celdas):
            if numero(celda) != precio:
                continue
            for previa in reversed(celdas[:j]):
                if ocupacion(previa) != "no especificado":
                    return ocupacion(previa)
    return "no especificado"


# ---------------------------------------------------------------- Mega Travel
def fechas_de_bloque(texto) -> list[str]:
    """'2027 | Mayo | : | 31 | Julio | : | 14, 19' -> dd/mm/aaaa."""
    fechas, anio, mes = [], None, None
    for parte in (x.strip() for x in texto.split("|")):
        if re.fullmatch(r"20\d\d", parte):
            anio = int(parte)
        elif parte.lower() in MESES:
            mes = MESES.index(parte.lower()) + 1
        elif anio and mes and re.fullmatch(r"\d{1,2}(\s*,\s*\d{1,2})*,?", parte):
            fechas += [f"{int(d):02d}/{mes:02d}/{anio}" for d in re.findall(r"\d+", parte)]
    return fechas


def _megatravel(url, obtener):
    html = obtener(url)
    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")
    producto = {}
    for script in soup.select('script[type="application/ld+json"]'):
        datos = json.loads(script.string)
        producto = next((n for n in datos.get("@graph", [datos]) if n.get("@type") == "Product"), producto)
    if not producto:
        return None
    props = {p["name"]: p["value"] for p in producto.get("additionalProperty", [])}
    oferta = producto.get("offers") or {}
    precio = numero(oferta.get("price"))
    texto = soup.get_text(" ", strip=True)

    incluye = texto_html(soup.select_one(".IncludeDetail"))
    no_incluye = texto_html(soup.select_one(".NotIncludeDetail"))
    impuestos = next((m.group(2) for m in re.finditer(
        r"Desde\s*\$?\s*([\d,]+)\s*(?:USD|MXN)\s*\+\s*\$?\s*([\d,]+)\s*IMP", texto)
        if numero(m.group(1)) == precio), "")
    tipo_cambio = re.search(r"\bTC\s*\$?\s*(\d{1,2}\.\d+)", texto)
    base = next((ocupacion(cat) for cat, imp in re.findall(r"(Doble|Triple|Sencilla)\s*\$\s*([\d,]+)", texto)
                 if numero(imp) == precio), "no especificado")

    if base == "no especificado" and precio:                  # tabla de tarifas por columnas
        base = base_de_tabla(html, precio)

    payload = payload_next(html)
    ref = re.search(r'"defaultHtml":"(\$[0-9a-f]+)"', payload)
    itinerario = texto_html(resolver(payload, ref.group(1))) if ref else ""

    salidas = soup.select_one("#salidas") or soup.select_one("#dm-salidas")
    bloque = salidas.get_text(" | ", strip=True) if salidas else ""
    fechas = fechas_de_bloque(bloque) or re.sub(r"^.*?disponibles\s*\|?", "", bloque).replace("|", "").strip()

    vuelo = "sí" if re.search(r"¡Incluye vuelo", texto) else vuelo_internacional(incluye, no_incluye)
    return {
        "Código del viaje": producto.get("sku"), "Nombre del viaje": producto.get("name"),
        "Días": props.get("Días"), "Noches": props.get("Noches"),
        "Países": props.get("Países"), "Ciudades": props.get("Ciudades"),
        "Precio desde": precio, "Moneda": oferta.get("priceCurrency"), "Impuestos": impuestos,
        "Tipo de cambio usado": tipo_cambio.group(1) if tipo_cambio and oferta.get("priceCurrency") == "USD" else "",
        "Base de ocupación": base, "Vuelo internacional": vuelo, "Aerolínea": props.get("Aerolíneas"),
        "Hoteles": hoteles_de_tabla(soup.select_one(".TableHotelsDetail")),
        "Incluye": incluye, "No incluye": no_incluye, "Itinerario": itinerario,
        "Fechas de salida": fechas, "Vigencia": oferta.get("priceValidUntil"),
    }


# ---------------------------------------------------------------- Operadora Consolid
def _consolid(url, obtener):
    html = obtener(url)
    if not html:
        return None
    payload = payload_next(html)
    inicio = payload.find('"travel":{')
    if inicio < 0:
        return None
    viaje, _ = json.JSONDecoder().raw_decode(payload, inicio + len('"travel":'))

    def campo(v):
        return resolver(payload, v.get("content") if isinstance(v, dict) else v)

    precio = numero(viaje.get("base_price"))
    incluye, no_incluye = texto_html(campo(viaje.get("includes"))), texto_html(campo(viaje.get("excludes")))
    destinos = viaje.get("destinations") or []
    return {
        "Código del viaje": viaje.get("code"), "Nombre del viaje": viaje.get("title"),
        "Días": viaje.get("duration_days"), "Noches": viaje.get("duration_nights"),
        "Países": [d.get("country") or "" for d in destinos], "Ciudades": [d.get("city") or "" for d in destinos],
        "Precio desde": precio, "Moneda": viaje.get("currency"),
        "Base de ocupación": base_de_tabla(campo(viaje.get("prices")), precio),
        "Vuelo internacional": vuelo_internacional(incluye, no_incluye),
        "Aerolínea": [a.get("name", "") if isinstance(a, dict) else a for a in viaje.get("airlines") or []],
        "Hoteles": hoteles_de_tabla(campo(viaje.get("hotel"))),
        "Incluye": incluye, "No incluye": no_incluye,
        "Itinerario": texto_html(campo(viaje.get("itinerary"))),
        "Fechas de salida": viaje.get("departure_days"), "Vigencia": viaje.get("vigencia"),
    }


# ---------------------------------------------------------------- Petra
API_PETRA = "https://ws.petra.mx/api/"


def _petra(url, obtener):
    cid = dict(parse_qsl(urlsplit(url).query)).get("cid")

    def api(ruta):
        texto = obtener(API_PETRA + ruta)
        return json.loads(texto) if texto else None

    detalle = api(f"CircuitoDetalleCiudadesItinerarios/{cid}")
    precios = api(f"CircuitoSalidasPrecios/{cid}")
    if not (cid and detalle and precios):
        return None
    salidas = api(f"CircuitoSalidasDias/{cid}") or {}

    desde = numero(precios.get("PrecioDesde"))
    elegida, terminos = None, []
    for categoria in precios.get("Precios") or []:
        for duracion in categoria.get("Duraciones") or []:
            for p in duracion.get("Precios") or []:
                terminos.append(p.get("FechaTermina") or "")
                if elegida is None and numero(p.get("Precio")) == desde:
                    elegida = duracion
    duracion = elegida or next(iter(precios.get("DuracionesList") or []), {})

    listas = {1: [], 0: []}
    for grupo in precios.get("PrecioIncluye") or []:
        listas[1 if grupo.get("Incluye") else 0] += [t["TextoIncluye"].strip() for t in grupo["TextosIncluye"]]
    incluye, no_incluye = "\n".join(listas[1]), "\n".join(listas[0])

    itinerario = "\n".join(
        f"DÍA {d.get('DiaNumber')}. {d.get('Ciudades') or ''}\n{texto_html(d.get('Descripcion'))}"
        for d in detalle.get("DescripcionPorDia") or [])

    fechas = [f"{int(d):02d}/{int(m['MesNum']):02d}/{m['Anio']}"
              for m in salidas.get("SalidasMesPorDias") or []
              for d in re.findall(r"\d+", m.get("ListadoDias") or "")]
    if not fechas:
        dmy = lambda f: "/".join(reversed(str(f).split("-")))          # aaaa-mm-dd -> dd/mm/aaaa
        fechas = [f"Diarias del {dmy(r['FechaIn'])} al {dmy(r['FechaOut'])}" if salidas.get("SalidasDiarias")
                  else dmy(r["FechaIn"]) for r in salidas.get("SalidasDiariasDatos") or []]

    moneda = precios.get("PrecioDesdeMoneda")
    tipo_cambio = ""
    if moneda == "USD":
        generales = api("GeneralesWeb/") or {}
        tipo_cambio = next((t.get("TCambio") for t in generales.get("TC") or []), "")
    paises = [p.get("Country", "") for r in detalle.get("RegionCountriesCities") or []
              for p in r.get("Countries") or []]
    return {
        "Código del viaje": cid, "Nombre del viaje": detalle.get("TituloFix"),
        "Días": duracion.get("Dias"), "Noches": duracion.get("Noches"),
        "Países": paises, "Ciudades": [c.get("Ciudad", "") for c in detalle.get("CitiesList") or []],
        "Precio desde": desde, "Moneda": moneda, "Tipo de cambio usado": tipo_cambio,
        "Base de ocupación": ocupacion(duracion.get("Leyenda")),
        "Vuelo internacional": vuelo_internacional(incluye, no_incluye),
        "Incluye": incluye, "No incluye": no_incluye, "Itinerario": itinerario,
        "Fechas de salida": fechas, "Vigencia": max(terminos, default=""),
    }


DETALLE = {"megatravel": _megatravel, "consolid": _consolid, "petra": _petra}


def extraer_detalle(fuente, url, obtener) -> dict | None:
    """None = no hay extractor o no se pudo leer la fuente."""
    extractor = DETALLE.get(fuente)
    return extractor(url, obtener) if extractor else None
