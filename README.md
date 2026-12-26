# MICTLAN

Extrae itinerarios de agencias de viajes y los concatena en un Excel.

## Carpetas

| Carpeta | Contenido |
|---|---|
| `mictlan/` | Código |
| `tests/` | Pruebas sin red y HTML de ejemplo |
| `plantillas/` | Plantilla del Excel (no se modifica) |
| `docs/` | Estándar del pipeline y mapa de variables |
| `datos/` | Salida, respaldos, logs y HTML de depuración (no va al repositorio) |

## Uso

    pip install -r requirements.txt
    python -m mictlan acceso      # status code de cada URL semilla
    python -m mictlan links       # links encontrados
    python -m mictlan extraer     # solo lo que no está en el Excel
    python -m mictlan extraer --actualizar   # vuelve a leer todo
    python -m pytest

Los parámetros (esperas, proxies, fuentes, destinos) están en `config.yaml`.

## Web (comparador)

App Streamlit en `app/`, esquema en `supabase/`. Cómo probarla y publicarla: `docs/despliegue.md`.
