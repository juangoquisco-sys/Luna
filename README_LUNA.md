# LUNA

Copia limpia del proyecto de estudio y compatibilizacion con IA local.

## Arquitectura actual

- Frontend UI: `app/main.py` sobre Streamlit.
- Backend HTTP: `luna/backend_api.py` sobre FastAPI.
- Motor IA: `luna/web_app.py` y `luna/background_worker.py`.

El frontend ya no consulta directamente el motor IA para compatibilizacion, historial, observaciones, evidencias e informes. Esos flujos pasan por el backend HTTP de LUNA.

## Ejecucion con Docker

```powershell
cd "D:\07 py\01 y1\P3\luna"
.\start_luna.ps1 -Mode Docker
```

La app queda expuesta en `http://localhost:8502` y PostgreSQL en `localhost:5434`.
El backend HTTP queda expuesto en `http://localhost:8602`.

## Ejecucion local en Windows

```powershell
cd "D:\07 py\01 y1\P3\luna"
python -m pip install -r requirements.txt
.\start_luna.ps1 -Mode Local
```

El lanzador inicia primero el backend HTTP en `8602` y luego la interfaz Streamlit. Si Docker ya usa `8502`, la version local se mueve al siguiente puerto libre.

Para el agente de una PC autorizada:

```powershell
cd "D:\07 py\01 y1\P3\luna"
python pc_activity_agent.py
```

Nota: la deteccion SMB/Windows y algunas lecturas LAN funcionan mejor ejecutando LUNA en Windows host. El contenedor Docker sirve para aislar app y base, pero Docker puede ver la red local de forma distinta a Windows.
