"""MICTLAN: comparador de precios de viajes. Ejecutar: streamlit run app/streamlit_app.py"""
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import pandas as pd
import streamlit as st

RAIZ = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(RAIZ), str(RAIZ / "app")]

import analisis                                              # noqa: E402
from mictlan import en_vivo, guardar                         # noqa: E402
from mictlan.continentes import CONTINENTE                   # noqa: E402
from mictlan.supabase_rest import SupabaseError, Tablas, iniciar_sesion, renovar_sesion  # noqa: E402
from mictlan.tablas import convertir                         # noqa: E402

st.set_page_config(page_title="MICTLAN | Comparador de viajes", layout="wide")

# El modo demo (sin login, lee el Excel local) solo se activa de forma explicita.
DEMO = os.environ.get("MICTLAN_DEMO") == "1"


def config():
    try:
        return st.secrets["SUPABASE_URL"].rstrip("/"), st.secrets["SUPABASE_ANON_KEY"]
    except (KeyError, FileNotFoundError):
        st.error("Falta configurar SUPABASE_URL y SUPABASE_ANON_KEY en los secretos de la app.")
        st.stop()


def guardar_sesion(datos):
    st.session_state.sesion = {"token": datos["access_token"], "refresh": datos["refresh_token"],
                               "vence": time.time() + datos.get("expires_in", 3600) - 60}


def sesion_valida(url, anon):
    """Token vigente del usuario; muestra el formulario si no hay sesion."""
    s = st.session_state.get("sesion")
    if s and time.time() >= s["vence"]:
        try:
            guardar_sesion(renovar_sesion(url, anon, s["refresh"]))
        except SupabaseError:
            del st.session_state.sesion
    if "sesion" in st.session_state:
        return st.session_state.sesion["token"]

    st.title("MICTLAN")
    with st.form("login"):
        email = st.text_input("Correo")
        password = st.text_input("Contraseña", type="password")
        if st.form_submit_button("Entrar"):
            try:
                guardar_sesion(iniciar_sesion(url, anon, email.strip(), password))
                st.rerun()
            except SupabaseError:
                st.error("Correo o contraseña incorrectos, o demasiados intentos.")
    st.stop()


# El token es parte de la clave de cache: nadie recibe datos sin una sesion propia.
@st.cache_data(ttl=3600, max_entries=20, show_spinner="Cargando precios...")
def leer_supabase(url, anon, token):
    t = Tablas(url, anon, token)
    return (t.leer("viajes", "id"), t.leer("viaje_paises", "viaje_id,pais"),
            t.leer("precios", "viaje_id,fecha_consulta"))


@st.cache_data(show_spinner="Leyendo el Excel...")
def leer_demo():
    from mictlan.cargar import leer_excel
    viajes, por_pais, precios = convertir(leer_excel(RAIZ / "datos/salida/base_itinerarios.xlsx"))
    ids = {(v["agencia"], v["codigo"]): i for i, v in enumerate(viajes, 1)}
    return ([{"id": ids[(v["agencia"], v["codigo"])], **v} for v in viajes],
            [{"viaje_id": ids[k], "pais": p} for k, ps in por_pais.items() for p in ps],
            [{"viaje_id": ids[k], **p} for k, p in precios])


# Compartido entre usuarios: mantiene la espera minima entre peticiones a cada agencia.
@st.cache_resource
def contexto_en_vivo():
    return en_vivo.crear_contexto()


VIGENCIA_CONSULTA = 600                       # segundos que se reutiliza una consulta ya hecha


@st.cache_resource
def consultas_recientes():
    return {}                                 # url -> (instante, resultado)


def convertir_resultado(fila):
    hora = datetime.now(timezone(timedelta(hours=-6))).replace(tzinfo=None, microsecond=0)     # centro de Mexico
    if fila:
        fila["Fecha de consulta"] = hora                        # cada consulta queda como registro propio
    viajes, _, precios = convertir([fila] if fila else [])
    if not viajes:
        return None
    return viajes[0], precios[0][1], hora.strftime("%d/%m/%Y %H:%M")


def guardar_en_base(viaje_id, resultado):
    """Modo con sesion: registra un precio en Supabase."""
    url, anon = config()
    viaje, precio, _ = resultado
    guardar.guardar_supabase(Tablas(url, anon, sesion_valida(url, anon)), viaje_id, viaje, precio)


def extraer(objetivo, resultados):
    """Consulta los viajes elegidos y registra cada precio obtenido; lo registrado se conserva si se detiene.
    Devuelve cuantos no se pudieron guardar."""
    recientes, pendientes, nuevos, fallos = consultas_recientes(), [], [], 0
    for f in objetivo.itertuples():
        previo = recientes.get(f.url)
        if previo and time.time() - previo[0] < VIGENCIA_CONSULTA:
            resultados[f.viaje_id] = previo[1]                  # ya esta registrada: no se repite
        else:
            pendientes.append((f.viaje_id, f.agencia, f.url))
    if not pendientes:
        return 0
    urls = {v: u for v, _, u in pendientes}
    barra = st.progress(0.0, text=f"Consultando {len(pendientes)} viajes...")
    try:
        for n, (viaje_id, fila) in enumerate(en_vivo.consultar_varios(contexto_en_vivo(), pendientes), 1):
            resultado = resultados[viaje_id] = convertir_resultado(fila)
            if resultado and DEMO:
                nuevos.append((urls[viaje_id], resultado, fila))       # el Excel se escribe una sola vez
            elif resultado:
                try:
                    guardar_en_base(viaje_id, resultado)
                    recientes[urls[viaje_id]] = (time.time(), resultado)
                except (SupabaseError, OSError):
                    fallos += 1
            barra.progress(n / len(pendientes), text=f"{n} de {len(pendientes)} viajes consultados")
        barra.empty()
    finally:                                            # tambien si la persona detiene la consulta
        if nuevos:
            if guardar.guardar_excel([fila for _, _, fila in nuevos]):
                recientes.update({url: (time.time(), r) for url, r, _ in nuevos})
            else:
                fallos += len(nuevos)
    return fallos


def extraccion_instantanea(opciones):
    """Recuadro sobre la tabla: elegir que actualizar, extraer y contrastar. opciones: {nombre: viajes}."""
    with st.container(border=True):
        selector, boton = st.columns([3, 1], vertical_alignment="bottom")
        alcance = selector.selectbox("Contrastar con el precio de este momento", list(opciones), index=None,
                                     placeholder="Elige qué actualizar",
                                     format_func=lambda n: f"{n} ({len(opciones[n])})")
        pulsado = boton.button("Extraer ahora", type="primary", width="stretch", disabled=alcance is None)
        if alcance:
            minutos = analisis.minutos_estimados(opciones[alcance])
            aviso = f"Tiempo estimado: {max(1, round(minutos))} min. " if minutos >= 0.75 else ""
            st.caption(aviso + "No cambies filtros mientras consulta: se interrumpe y conserva lo ya obtenido. "
                       "Cada precio se registra con su fecha, sin borrar los anteriores; "
                       "lo consultado hace menos de 10 minutos no se repite.")
        if pulsado:
            objetivo = opciones[alcance]
            # "antes" es la foto previa al guardado: contra ella se compara.
            consulta = {"alcance": alcance, "antes": objetivo.copy(), "resultados": {}, "fallos": 0}
            st.session_state.consulta = consulta
            try:
                consulta["fallos"] = extraer(objetivo, consulta["resultados"])
            finally:
                leer_demo.clear() if DEMO else leer_supabase.clear()
            st.rerun()                                           # la tabla vuelve a leer lo guardado


def mostrar_resultados():
    consulta = st.session_state.get("consulta")
    if not consulta or not consulta["resultados"]:
        return
    alcance, pedidos, resultados = consulta["alcance"], consulta["antes"], consulta["resultados"]
    tabla = analisis.resumen_contraste(pedidos, resultados)
    cuenta = tabla["Estado"].value_counts()
    st.markdown("**Resultado de la extracción**")
    st.caption(f"{alcance}: {len(resultados)} de {len(pedidos)} consultados · {cuenta.get('cambió', 0)} con cambios · "
               f"{cuenta.get('sin cambios', 0)} sin cambios · {cuenta.get('no respondió', 0)} sin respuesta")
    if consulta["fallos"]:
        st.error(f"{consulta['fallos']} precios no se pudieron guardar. " +
                 ("Cierra el Excel y vuelve a extraer." if DEMO else "Vuelve a extraer en unos minutos."))
    st.dataframe(tabla, hide_index=True, width="stretch", column_config={
        "Total antes": st.column_config.NumberColumn(format="$%,.0f"),
        "Total ahora": st.column_config.NumberColumn(format="$%,.0f"),
        "Diferencia": st.column_config.NumberColumn(format="%,.0f"),
        "Enlace": st.column_config.LinkColumn(display_text="Ver plan")})
    st.download_button("Descargar contraste", a_excel(tabla), "contraste.xlsx")


def detalle(fila):
    st.subheader("Detalle del viaje elegido")
    st.text(f"{fila['agencia']} · {fila['nombre']}\nPrecio consultado el {fecha_corta(fila['fecha_consulta'])}\n{fila['url']}")
    st.link_button("Ver el plan en la agencia", fila["url"])
    consulta = st.session_state.get("consulta")
    resultado = consulta and consulta["resultados"].get(fila["viaje_id"])
    if resultado:
        antes = consulta["antes"].set_index("viaje_id").loc[fila["viaje_id"]]
        viaje, precio, hora = resultado
        tabla, nuevas, retiradas = analisis.contraste(antes, viaje, precio)
        st.caption(f"Antes: {fecha_corta(antes['fecha_consulta'])} · Extraído: {hora} (CDMX).")
        st.dataframe(tabla.rename(columns={"Guardado": "Antes"}), hide_index=True, width="stretch")
        if nuevas:
            st.text("Fechas de salida nuevas: " + ", ".join(nuevas))
        if retiradas:
            st.text("Fechas de salida que ya no aparecen: " + ", ".join(retiradas))
    for campo, titulo in [("ciudades", "Ciudades"), ("fechas_salida", "Fechas de salida"), ("aerolinea", "Aerolínea"),
                          ("hoteles", "Hoteles"), ("incluye", "Incluye"), ("no_incluye", "No incluye"),
                          ("itinerario", "Itinerario")]:
        if isinstance(fila[campo], str) and fila[campo]:
            with st.expander(titulo):
                st.text(fila[campo])                       # texto de terceros: nunca como HTML o markdown


def fecha_corta(valor):
    f = pd.Timestamp(valor)
    return f.strftime("%d/%m/%Y %H:%M" if f.hour or f.minute else "%d/%m/%Y")


def a_excel(tabla):
    salida = BytesIO()
    tabla.to_excel(salida, index=False, engine="openpyxl")
    return salida.getvalue()


if DEMO:
    viajes, paises, precios = leer_demo()
    st.sidebar.warning("Modo demo: datos del Excel local, sin inicio de sesión.")
else:
    url, anon = config()
    token = sesion_valida(url, anon)
    if st.sidebar.button("Cerrar sesión"):
        del st.session_state.sesion
        st.rerun()
    viajes, paises, precios = leer_supabase(url, anon, token)

if not precios:
    st.info("La base de datos está vacía. Falta cargar el Excel.")
    st.stop()

df = analisis.preparar(viajes, paises, precios)

st.title("Comparador de viajes")
opciones = analisis.destinos(paises)
destino = st.sidebar.selectbox("Destino", opciones, index=None, placeholder="Elige un país")
if not destino:
    st.info(f"Elige un destino en la barra lateral. Hay {len(opciones)} países y {df['viaje_id'].nunique()} viajes.")
    st.stop()

ultimos = analisis.vigentes(df)                          # filtros y comparacion usan lo mas reciente
sel = analisis.del_destino(ultimos, paises, destino)
agencias = st.sidebar.multiselect("Agencias", sorted(sel["agencia"].unique()), default=sorted(sel["agencia"].unique()))
sel = sel[sel["agencia"].isin(agencias)]
bases = sorted(sel["base_ocupacion"].dropna().unique())
# Arranca en "todas": hay agencias que solo cotizan en triple o cuadruple y quedarian ocultas.
base = st.sidebar.selectbox("Base de ocupación", ["todas", *bases])
if base != "todas":
    sel = sel[sel["base_ocupacion"] == base]
if sel["dias"].notna().any() and sel["dias"].min() < sel["dias"].max():
    lo, hi = int(sel["dias"].min()), int(sel["dias"].max())
    rango = st.sidebar.slider("Duración (días)", lo, hi, (lo, hi))
    sel = sel[sel["dias"].between(*rango) | sel["dias"].isna()]
if sel.empty:
    st.warning("No hay viajes con esos filtros.")
    st.stop()

actual = sel.sort_values("total_mxn")
registros = df[df["viaje_id"].isin(actual["viaje_id"])]      # historial completo de lo filtrado
comparar, estadistica, serie = st.tabs(["Comparar", "Estadística", "Series de tiempo"])

with comparar:
    columnas = {"agencia": "Agencia", "total_mxn": "Total MXN", "fecha_consulta": "Consultado", "url": "Enlace",
                "base_ocupacion": "Base", "nombre": "Viaje", "dias": "Días", "precio": "Precio", "moneda": "Moneda",
                "impuestos": "Impuestos", "vuelo_internacional": "Vuelo int.", "paises": "Países", "avisos": "Avisos",
                "registros": "Registros"}
    actual = actual.assign(registros=actual["viaje_id"].map(registros["viaje_id"].value_counts()))
    tabla = actual[list(columnas)].rename(columns=columnas)
    tabla["Consultado"] = tabla["Consultado"].map(fecha_corta)

    # La clave cambia con los resultados: una casilla marcada nunca apunta a otro viaje.
    clave_tabla = f"tabla_{hash(tuple(actual['viaje_id']))}"
    estado = st.session_state.get(clave_tabla)
    marcadas = estado["selection"]["rows"] if estado else []
    marcado = actual.iloc[marcadas[0]] if marcadas else None

    todos = ultimos
    opciones = {}
    if marcado is not None:
        opciones["Viaje marcado en la tabla"] = actual.iloc[marcadas]
    opciones[f"Resultados de la tabla: {destino}"] = actual
    for region in sorted(set(CONTINENTE.values())):
        ids = {p["viaje_id"] for p in paises if CONTINENTE.get(p["pais"]) == region}
        zona = todos[todos["viaje_id"].isin(ids) & todos["agencia"].isin(agencias)]
        if len(zona):
            opciones[f"Continente: {region}"] = zona
    for agencia in agencias:
        opciones[f"Agencia completa: {agencia}"] = todos[todos["agencia"] == agencia]
    extraccion_instantanea(opciones)
    if actual["base_ocupacion"].nunique() > 1:
        st.warning("Se muestran bases de ocupación distintas (columna Base). El precio por persona en cuádruple o "
                   "triple no es comparable con el de doble: usa el filtro de la izquierda.")
    mostrar_resultados()

    st.caption("Total = (precio desde + impuestos) × tipo de cambio. Revisa la columna de avisos antes de comparar. "
               "Marca la casilla de un viaje para ver su detalle debajo.")
    st.dataframe(tabla, hide_index=True, width="stretch", key=clave_tabla, on_select="rerun",
                 selection_mode="single-row", column_config={
                     "Total MXN": st.column_config.NumberColumn(format="$%,.0f"),
                     "Enlace": st.column_config.LinkColumn(display_text="Ver plan")})
    st.download_button("Descargar Excel", a_excel(tabla), f"comparativo_{destino}.xlsx")
    if marcado is not None:
        detalle(marcado)

with estadistica:
    datos = analisis.resumen(actual)
    st.dataframe(datos, hide_index=True, width="stretch")
    if not datos.empty:
        st.bar_chart(datos, x="agencia", y="mediana", x_label="Agencia", y_label="Mediana (MXN)")

with serie:
    historia = registros.dropna(subset=["total_mxn"])
    general = analisis.por_quincena(historia)
    st.subheader("Mediana por agencia y quincena")
    if general["periodo"].nunique() < 2:
        st.info("Solo hay una quincena de datos. Esta tendencia aparece a partir de la segunda.")
    else:
        st.line_chart(general.pivot_table(index="periodo", columns="agencia", values="total_mxn", aggfunc="median"))
    cambios = analisis.variaciones(historia)
    if not cambios.empty:
        st.subheader("Variación frente al registro anterior")
        st.dataframe(cambios[["agencia", "nombre", "anterior", "total_mxn", "cambio_pct"]].sort_values("cambio_pct"),
                     hide_index=True, width="stretch")
    st.subheader("Historial de un viaje")
    nombres_h = dict(zip(historia["viaje_id"], historia["agencia"] + " · " + historia["nombre"]))
    if nombres_h:
        uno = st.selectbox("Viaje", list(nombres_h), format_func=nombres_h.get)
        h = historia[historia["viaje_id"] == uno].sort_values("fecha_consulta")
        if len(h) > 1:
            st.line_chart(h, x="fecha_consulta", y="total_mxn", x_label="Fecha de consulta", y_label="Total MXN")
        st.dataframe(h[["fecha_consulta", "precio", "moneda", "impuestos", "tc", "total_mxn"]], hide_index=True,
                     column_config={"fecha_consulta": st.column_config.DatetimeColumn("Consultado",
                                                                                      format="DD/MM/YYYY HH:mm")})
