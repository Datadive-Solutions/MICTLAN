# Publicar la web (Streamlit Community Cloud + Supabase + GitHub Actions)

## Probar en tu PC sin cuentas

    pip install -r app/requirements.txt
    $env:MICTLAN_DEMO="1"; streamlit run app/streamlit_app.py

Modo demo: lee `datos/salida/base_itinerarios.xlsx` y no pide sesión. No lo actives en la nube.

## 1. Supabase

1. Crear un proyecto (plan Free).
2. SQL Editor: ejecutar `supabase/migrations/001_esquema.sql`.
3. Authentication: **desactivar el registro de usuarios nuevos** y los accesos anónimos.
   Es obligatorio: cualquier cuenta con sesión puede leer los datos.
4. Authentication > Users: crear cada usuario (correo y contraseña larga, confirmado).
5. Copiar la URL del proyecto y, en Settings > API Keys, la clave **publishable** (`sb_publishable_...`)
   y la clave **secret** (`sb_secret_...`).

Las claves heredadas `anon` y `service_role` se retiran a principios de 2027: no usarlas.
Las variables conservan su nombre anterior:

| Variable | Valor que va dentro |
|---|---|
| `SUPABASE_ANON_KEY` | clave publishable (la usa la app) |
| `SUPABASE_SERVICE_ROLE_KEY` | clave secret (solo cargador y GitHub Actions) |

## 2. Carga inicial desde el Excel

    $env:SUPABASE_URL="https://TU-PROYECTO.supabase.co"
    $env:SUPABASE_SERVICE_ROLE_KEY="..."
    python -m mictlan.cargar

La clave secret salta todas las reglas de acceso: no la guardes en el repositorio ni en la app.

## 3. GitHub (repositorio privado)

1. Subir el proyecto. `datos/` queda fuera por `.gitignore`.
2. Settings > Secrets and variables > Actions: `SUPABASE_URL` y `SUPABASE_SERVICE_ROLE_KEY`.
3. Actions > Extraccion quincenal > Run workflow, para comprobar que las agencias responden
   desde GitHub antes de confiar en la programación.

## 4. Streamlit Community Cloud

1. New app, elegir el repositorio y el archivo `app/streamlit_app.py`.
2. Secrets: `SUPABASE_URL` y `SUPABASE_ANON_KEY` (ver `.streamlit/secrets.toml.example`).
3. Sharing: si la app queda privada, cada usuario tendrá que estar invitado también en Streamlit.
   Puede dejarse pública: los datos siguen protegidos por el inicio de sesión.

## Botón "Extraer ahora"

Consulta en las agencias el viaje marcado, los resultados de la tabla, un continente o una agencia completa,
los compara con el precio anterior y añade lo obtenido como registro nuevo, sin borrar los anteriores: en modo demo como otra fila del Excel
(con respaldo previo) y con sesión mediante la función `guardar_consulta`, que anota quién lo hizo.
La tabla comparativa muestra el registro más reciente de cada viaje. Petra marca el ritmo (unos 25 s por viaje).
La misma consulta se reutiliza 10 minutos. Desde Streamlit Cloud las agencias podrían bloquear la petición:
hay que comprobarlo al publicar.

## Pendiente

- Segundo factor (TOTP).
- Respaldo de la base: el Excel de cada corrida se guarda 90 días en Actions.
