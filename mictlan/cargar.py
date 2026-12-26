"""Sube el Excel a Supabase: python -m mictlan.cargar [ruta.xlsx]

Requiere SUPABASE_URL y SUPABASE_SERVICE_ROLE_KEY en el entorno. Repetirlo no duplica filas.
"""
import os
import sys

from openpyxl import load_workbook

from .supabase_rest import Tablas
from .tablas import convertir


def leer_excel(ruta):
    wb = load_workbook(ruta, read_only=True)
    filas = wb["Base"].iter_rows(values_only=True)
    encabezados = next(filas)
    salida = [dict(zip(encabezados, f)) for f in filas if f and f[0]]
    wb.close()
    return salida


def cargar(tablas, filas):
    viajes, por_pais, precios = convertir(filas)
    if not viajes:
        raise SystemExit("No hay filas validas que cargar")
    guardados = tablas.upsert("viajes", viajes, "agencia,codigo", devolver=True)
    ids = {(v["agencia"], v["codigo"]): v["id"] for v in guardados}
    lista = list(ids.values())
    for i in range(0, len(lista), 200):                 # reemplaza los paises de lo cargado
        tablas.borrar("viaje_paises", {"viaje_id": f"in.({','.join(map(str, lista[i:i + 200]))})"})
    tablas.upsert("viaje_paises", [{"viaje_id": ids[k], "pais": p} for k, ps in por_pais.items() for p in ps],
                  "viaje_id,pais")
    # Lo ya registrado nunca se reescribe: volver a cargar solo anade las fechas que faltan.
    tablas.upsert("precios", [{"viaje_id": ids[k], **p} for k, p in precios], "viaje_id,fecha_consulta", ignorar=True)
    return len(viajes), len(filas) - len(precios)


def main():
    url, clave = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not (url and clave):
        raise SystemExit("Faltan SUPABASE_URL y SUPABASE_SERVICE_ROLE_KEY")
    ruta = sys.argv[1] if len(sys.argv) > 1 else "datos/salida/base_itinerarios.xlsx"
    cargadas, omitidas = cargar(Tablas(url, clave), leer_excel(ruta))
    print(f"Viajes: {cargadas} | filas omitidas: {omitidas}")


if __name__ == "__main__":
    main()
