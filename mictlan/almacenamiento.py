"""Excel maestro: copia de la plantilla, backup, upsert por Agencia + Codigo/URL y guardado atomico.

Se edita con openpyxl celda por celda para conservar la hoja Diccionario y el formato.
"""
import os
import shutil
import tempfile
from copy import copy
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from .esquema import CALCULADAS, COLUMNAS
from .scraper_core import log


def claves(fila):
    """Claves naturales de una fila; coincide si comparte cualquiera."""
    agencia = str(fila.get("Agencia") or "").strip()
    return [(agencia, campo, str(fila[campo]).strip())
            for campo in ("Código del viaje", "URL") if agencia and fila.get(campo)]


# Datos descriptivos: si una consulta nueva no los trae, el registro nuevo conserva los del anterior.
# Precio, impuestos, tipo de cambio y salidas nunca se arrastran: serian datos no observados.
DESCRIPTIVAS = {"Código del viaje", "Nombre del viaje", "Días", "Noches", "Países", "Ciudades",
                "Vuelo internacional", "Aerolínea", "Hoteles", "Incluye", "No incluye", "Itinerario"}


def momento(v):
    """Fecha de consulta comparable (con hora si la tiene)."""
    if isinstance(v, datetime):
        return v.replace(microsecond=0)
    return datetime(v.year, v.month, v.day) if isinstance(v, date) else None


class AlmacenExcel:
    def __init__(self, cfg):
        self.plantilla = Path(cfg["plantilla"])
        self.ruta = Path(cfg["directorio"]) / cfg["archivo"]
        self.hoja = cfg["hoja"]
        self.dir_bk = Path(cfg["directorio_backups"])
        self.cfg = cfg

    def backup(self):
        if not (self.cfg["backup_antes_de_actualizar"] and self.ruta.exists()):
            return None
        self.dir_bk.mkdir(parents=True, exist_ok=True)
        destino = self.dir_bk / f"{self.ruta.stem}_{datetime.now():%Y%m%d_%H%M%S_%f}.xlsx"
        shutil.copy2(self.ruta, destino)
        log.info(f"[BACKUP] {destino.name}")
        for viejo in sorted(self.dir_bk.glob(f"{self.ruta.stem}_*.xlsx"))[:-self.cfg["max_backups"]]:
            viejo.unlink()
        return destino

    def _abrir(self):
        if not self.ruta.exists():
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.plantilla, self.ruta)
        wb = load_workbook(self.ruta)
        ws = wb[self.hoja]
        encabezados = [c.value for c in ws[1]]
        if encabezados[:len(COLUMNAS)] != COLUMNAS:
            raise ValueError(f"Los encabezados de '{self.hoja}' no coinciden con esquema.py")
        return wb, ws

    def _leer_hoja(self, ws):
        """(numero_de_fila, dict) de cada fila con Agencia."""
        for n in range(2, ws.max_row + 1):
            fila = {c: ws.cell(n, i).value for i, c in enumerate(COLUMNAS, 1)}
            if fila["Agencia"]:
                yield n, fila

    def leer(self):
        if not self.ruta.exists():
            return []
        _, ws = self._abrir()
        return [fila for _, fila in self._leer_hoja(ws)]

    def upsert(self, filas, modo="historial"):
        """historial: cada fecha de consulta es un registro aparte; solo se reescribe el de la misma fecha
        (reintentos del mismo lote). rellenar: completa celdas vacias del registro mas reciente."""
        res = {"insertadas": 0, "actualizadas": 0}
        if not filas:
            return res
        self.backup()
        wb, ws = self._abrir()
        exactos, recientes, ultima = {}, {}, 1

        def indexar(n, fila):
            cuando = momento(fila.get("Fecha de consulta"))
            for k in claves(fila):
                exactos[k, cuando] = n
                if k not in recientes or (cuando or datetime.min) >= recientes[k][0]:
                    recientes[k] = (cuando or datetime.min, n)

        for n, fila in self._leer_hoja(ws):
            ultima = n
            indexar(n, fila)
        for fila in filas:
            previo = next((recientes[k][1] for k in claves(fila) if k in recientes), None)
            if modo == "rellenar":
                n = previo
            else:
                cuando = momento(fila.get("Fecha de consulta"))
                n = next((exactos[k, cuando] for k in claves(fila) if (k, cuando) in exactos), None)
            nueva = n is None
            if nueva:
                ultima += 1
                n = ultima
            res["insertadas" if nueva else "actualizadas"] += 1
            for i, col in enumerate(COLUMNAS, 1):
                celda = ws.cell(n, i)
                if n > 2 and ws.cell(2, i).has_style:
                    celda._style = copy(ws.cell(2, i)._style)
                if col in CALCULADAS:
                    celda.value = self.cfg["formula_total_mxn"].format(f=n)
                    continue
                valor = fila.get(col)
                if valor in ("", None) and nueva and previo and col in DESCRIPTIVAS:
                    valor = ws.cell(previo, i).value
                if valor in ("", None) or (modo == "rellenar" and celda.value not in ("", None)):
                    continue
                if isinstance(valor, str):
                    valor = ILLEGAL_CHARACTERS_RE.sub("", valor)
                celda.value = valor
                if isinstance(valor, str):
                    celda.data_type = "s"          # texto web nunca se interpreta como formula
                if isinstance(valor, date):
                    con_hora = isinstance(valor, datetime) and (valor.hour or valor.minute)
                    celda.number_format = "dd/mm/yyyy hh:mm" if con_hora else "dd/mm/yyyy"
                if col == "URL":
                    celda.hyperlink = valor
            indexar(n, {c: ws.cell(n, i).value for i, c in enumerate(COLUMNAS, 1)})
        self._guardar(wb)
        log.info(f"[EXCEL] {res} -> {self.ruta.name}")
        return res

    def _guardar(self, wb):
        fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=self.ruta.parent)
        os.close(fd)
        wb.save(tmp)
        try:
            os.replace(tmp, self.ruta)
        except PermissionError:
            alterno = self.ruta.with_name(f"{self.ruta.stem}_PENDIENTE_{datetime.now():%H%M%S_%f}.xlsx")
            os.replace(tmp, alterno)
            log.error(f"[EXCEL] {self.ruta.name} esta abierto en Excel. Guardado en {alterno.name}")
