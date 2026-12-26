"""Calculos de la app: precio comparable en MXN, filtros y estadistica."""
import pandas as pd


def preparar(viajes, paises, precios):
    """Una fila por viaje y fecha de consulta, con total en MXN y avisos de comparabilidad."""
    v = pd.DataFrame(viajes)
    p = pd.DataFrame(precios)
    df = p.merge(v, left_on="viaje_id", right_on="id")
    for c in ("precio", "impuestos", "tipo_cambio"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    fecha = pd.to_datetime(df["fecha_consulta"], format="ISO8601")
    df["fecha_consulta"] = fecha
    # Quincena: agrupa las graficas generales. Todos los registros se conservan.
    df["periodo"] = fecha.dt.to_period("M").dt.to_timestamp() + pd.to_timedelta((fecha.dt.day > 15) * 15, unit="D")
    df = df.sort_values("fecha_consulta", kind="stable")

    usd = df["moneda"] == "USD"
    # Una quincena sin ningun tipo de cambio publicado usa el de la mas cercana.
    tc_periodo = (df[usd].groupby("periodo")["tipo_cambio"].median()
                  .reindex(sorted(df["periodo"].unique())).ffill().bfill())
    df["tc_estimado"] = usd & df["tipo_cambio"].isna()
    df["tc"] = df["tipo_cambio"].where(~df["tc_estimado"], df["periodo"].map(tc_periodo))
    df.loc[~usd, "tc"] = 1.0
    df["total_mxn"] = ((df["precio"] + df["impuestos"].fillna(0)) * df["tc"]).round(2)
    df["avisos"] = [
        ", ".join(filter(None, ["sin impuestos publicados" if pd.isna(i) else "",
                                "tipo de cambio estimado" if t else ""]))
        for i, t in zip(df["impuestos"], df["tc_estimado"])]

    lugares = pd.DataFrame(paises).groupby("viaje_id")["pais"].apply(lambda s: ", ".join(sorted(s)))
    df["paises"] = df["viaje_id"].map(lugares).fillna("")
    return df.reset_index(drop=True)


def vigentes(df):
    """El registro mas reciente de cada viaje."""
    return df.sort_values("fecha_consulta", kind="stable").groupby("viaje_id").tail(1)


def por_quincena(df):
    """El ultimo registro de cada viaje en cada quincena, para no pesar mas al mas consultado."""
    return df.sort_values("fecha_consulta", kind="stable").groupby(["viaje_id", "periodo"]).tail(1)


def destinos(paises):
    return sorted({p["pais"] for p in paises})


def del_destino(df, paises, destino):
    ids = {p["viaje_id"] for p in paises if p["pais"] == destino}
    return df[df["viaje_id"].isin(ids)]


def contraste(guardado, nuevo, nuevos_precios):
    """Compara lo guardado (fila de preparar) con lo recien consultado (tablas.convertir).
    Devuelve (tabla, fechas de salida nuevas, fechas que ya no aparecen)."""
    nuevo = {**nuevo, **nuevos_precios}
    precio, impuestos = nuevos_precios["precio"], nuevos_precios["impuestos"]
    tc = 1.0 if nuevos_precios["moneda"] == "MXN" else nuevos_precios["tipo_cambio"]
    if tc is None and guardado["moneda"] == nuevos_precios["moneda"]:
        tc = guardado["tc"]                        # la agencia no publica tipo de cambio
    total = None if tc is None or pd.isna(tc) else round((precio + (impuestos or 0)) * tc, 2)

    def texto(v):
        if v is None or (not isinstance(v, str) and pd.isna(v)) or v == "":
            return "sin dato"
        return f"{v:,.2f}" if isinstance(v, float) else str(v)

    filas = []
    for campo, antes, ahora in [
            ("Precio desde", guardado["precio"], precio), ("Moneda", guardado["moneda"], nuevos_precios["moneda"]),
            ("Impuestos", guardado["impuestos"], impuestos),
            ("Tipo de cambio", guardado["tc"], tc), ("Total MXN", guardado["total_mxn"], total),
            ("Base de ocupación", guardado["base_ocupacion"], nuevos_precios["base_ocupacion"]),
            ("Vigencia", guardado["vigencia"], nuevo["vigencia"])]:
        a, b = texto(antes), texto(ahora)
        filas.append({"Dato": campo, "Guardado": a, "Ahora": b, "Cambió": "sí" if a != b else "no"})

    def fechas(v):
        return [x.strip() for x in v.split(",") if x.strip()] if isinstance(v, str) else []

    antes, ahora = fechas(guardado["fechas_salida"]), fechas(nuevo["fechas_salida"])
    return (pd.DataFrame(filas), [x for x in ahora if x not in antes], [x for x in antes if x not in ahora])


SEGUNDOS = {"Mega Travel": 4, "Petra": 25, "Operadora Consolid": 3}      # medidos por viaje


def minutos_estimados(viajes):
    """Las agencias se consultan a la vez: manda la mas lenta."""
    cuenta = viajes["agencia"].value_counts()
    return max((n * SEGUNDOS.get(a, 10) for a, n in cuenta.items()), default=0) / 60


def resumen_contraste(df, resultados):
    """Una fila por viaje consultado. resultados: {viaje_id: (viaje, precio, hora) o None}."""
    filas = []
    for _, f in df[df["viaje_id"].isin(resultados)].iterrows():
        base = {"Agencia": f["agencia"], "Viaje": f["nombre"], "Total antes": f["total_mxn"],
                "Total ahora": None, "Diferencia": None, "Estado": "no respondió", "Cambios": "",
                "Consultado ahora": "", "Enlace": f["url"]}
        if resultados[f["viaje_id"]]:
            viaje, precio, hora = resultados[f["viaje_id"]]
            tabla, nuevas, retiradas = contraste(f, viaje, precio)
            cambios = tabla.loc[tabla["Cambió"] == "sí", "Dato"].tolist()
            if nuevas or retiradas:
                cambios.append("Fechas de salida")
            total = tabla.set_index("Dato")["Ahora"]["Total MXN"]
            total = None if total == "sin dato" else float(total.replace(",", ""))
            base.update({"Total ahora": total, "Diferencia": None if total is None else total - f["total_mxn"],
                         "Estado": "cambió" if cambios else "sin cambios", "Cambios": ", ".join(cambios),
                         "Consultado ahora": hora})
        filas.append(base)
    orden = {"cambió": 0, "no respondió": 1, "sin cambios": 2}
    columnas = ["Agencia", "Estado", "Total antes", "Total ahora", "Diferencia", "Viaje", "Cambios",
                "Consultado ahora", "Enlace"]
    return pd.DataFrame(sorted(filas, key=lambda x: orden[x["Estado"]]), columns=columnas)


def resumen(df):
    """Estadistica descriptiva del total en MXN por agencia."""
    g = df.dropna(subset=["total_mxn"]).groupby("agencia")["total_mxn"]
    return g.agg(viajes="count", minimo="min", mediana="median", promedio="mean",
                 maximo="max", desviacion="std").round(0).reset_index()


def variaciones(df):
    """Cambio del total entre los dos ultimos registros de cada viaje."""
    d = df.dropna(subset=["total_mxn"]).sort_values("fecha_consulta", kind="stable")
    d = d.assign(anterior=d.groupby("viaje_id")["total_mxn"].shift())
    d = d.groupby("viaje_id").tail(1).dropna(subset=["anterior"])
    return d.assign(cambio_pct=((d["total_mxn"] / d["anterior"] - 1) * 100).round(1))
