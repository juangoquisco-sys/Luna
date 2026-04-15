import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
import streamlit as st

try:
    from .monitoring import (
        ingest_network_source,
        init_monitoring_db,
        load_agent_heartbeats,
        load_monitoring_summary,
        load_network_sources,
        load_technical_documents,
        load_workstation_activity,
        upsert_network_source,
    )
    from .utils import project_rows_to_records
except ImportError:
    from monitoring import (
        ingest_network_source,
        init_monitoring_db,
        load_agent_heartbeats,
        load_monitoring_summary,
        load_network_sources,
        load_technical_documents,
        load_workstation_activity,
        upsert_network_source,
    )
    from utils import project_rows_to_records


PROJECT_DIR = Path(__file__).resolve().parents[1]
ENV_PATH = PROJECT_DIR / ".env"
load_dotenv(ENV_PATH)


st.set_page_config(page_title="LUNA", layout="wide")


def get_conn():
    return psycopg.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.getenv("DB_NAME", "ingenieria_db"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", "postgres"),
    )


def init_db():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS proyectos (
                    id SERIAL PRIMARY KEY,
                    nombre TEXT NOT NULL,
                    ubicacion TEXT,
                    created_at TIMESTAMP DEFAULT now()
                );
                """
            )
        conn.commit()
        init_monitoring_db(conn)


def save_project(nombre: str, ubicacion: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO proyectos (nombre, ubicacion) VALUES (%s, %s);",
                (nombre.strip(), ubicacion.strip()),
            )
        conn.commit()


def load_projects():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, nombre, ubicacion, created_at
                FROM proyectos
                ORDER BY id DESC;
                """
            )
            return cur.fetchall()


def build_source_label(source):
    status = "activa" if source["activo"] else "pausada"
    return f"{source['nombre']} | {source['ruta']} | {status}"


def run_source_scan(source_ids):
    results = []
    with get_conn() as conn:
        for source_id in source_ids:
            results.append(ingest_network_source(conn, source_id))
    return results


def render_projects_panel(db_ready: bool):
    st.subheader("Registro de proyectos")

    nombre = st.text_input("Nombre del proyecto", disabled=not db_ready)
    ubicacion = st.text_input("Ubicacion", disabled=not db_ready)

    if st.button("Guardar", disabled=not db_ready):
        if not nombre.strip():
            st.error("El nombre del proyecto es obligatorio.")
        else:
            try:
                save_project(nombre, ubicacion)
            except psycopg.Error as exc:
                st.error("No se pudo guardar el proyecto.")
                st.code(str(exc))
            else:
                st.success(f"Proyecto guardado: {nombre.strip()} - {ubicacion.strip()}")

    st.caption("Base minima de proyectos para relacionar documentos y actividad tecnica.")

    st.divider()
    st.subheader("Proyectos guardados")

    if not db_ready:
        return

    try:
        rows = load_projects()
    except psycopg.Error as exc:
        st.error("No se pudieron cargar los proyectos.")
        st.code(str(exc))
        return

    st.dataframe(
        project_rows_to_records(rows),
        width="stretch",
        column_config={
            "id": "ID",
            "nombre": "Nombre",
            "ubicacion": "Ubicacion",
            "created_at": "Fecha de creacion",
        },
    )


def render_learning_panel(db_ready: bool):
    st.divider()
    st.subheader("Aprendizaje desde red local y PCs autorizadas")
    st.write(
        "Este MVP lee carpetas tecnicas compartidas y recibe actividad desde agentes instalados "
        "en PCs autorizadas. No inspecciona trafico del MikroTik ni contenido personal."
    )

    if not db_ready:
        return

    with st.form("network_source_form"):
        source_name = st.text_input("Nombre de la fuente", placeholder="Servidor de proyectos")
        source_path = st.text_input(
            "Ruta compartida",
            placeholder="\\\\servidor\\proyectos o Z:\\Proyectos",
        )
        max_depth = st.number_input("Profundidad maxima", min_value=1, max_value=12, value=4)
        save_source = st.form_submit_button("Registrar fuente tecnica")

    if save_source:
        if not source_name.strip() or not source_path.strip():
            st.error("Completa el nombre y la ruta compartida.")
        else:
            try:
                with get_conn() as conn:
                    source_id = upsert_network_source(conn, source_name, source_path, max_depth=max_depth)
                st.success(f"Fuente registrada con id {source_id}.")
            except (psycopg.Error, ValueError, OSError) as exc:
                st.error("No se pudo registrar la fuente tecnica.")
                st.code(str(exc))

    try:
        with get_conn() as conn:
            summary = load_monitoring_summary(conn)
            sources = load_network_sources(conn)
            documents = load_technical_documents(conn, limit=200)
            agents = load_agent_heartbeats(conn)
            activity = load_workstation_activity(conn, limit=200)
    except psycopg.Error as exc:
        st.error("No se pudo cargar el panel de aprendizaje.")
        st.code(str(exc))
        return

    metric_cols = st.columns(3)
    metric_cols[0].metric("Fuentes activas", summary["active_sources"])
    metric_cols[1].metric("Documentos tecnicos activos", summary["active_documents"])
    metric_cols[2].metric("Agentes vivos (10 min)", summary["live_agents"])

    if sources:
        labels = {build_source_label(source): source["id"] for source in sources}
        selected_label = st.selectbox("Fuente para escaneo manual", list(labels))
        scan_cols = st.columns(2)

        if scan_cols[0].button("Escanear fuente seleccionada", use_container_width=True):
            try:
                with st.spinner("Leyendo documentos tecnicos de la fuente seleccionada..."):
                    results = run_source_scan([labels[selected_label]])
                result = results[0]
                st.success(
                    "Escaneo completado: "
                    f"{result['documents_found']} archivos, "
                    f"{result['inserted']} nuevos, "
                    f"{result['updated']} actualizados, "
                    f"{result['missing']} ya no disponibles."
                )
            except (psycopg.Error, ValueError, FileNotFoundError, OSError) as exc:
                st.error("No se pudo completar el escaneo.")
                st.code(str(exc))

        active_source_ids = [source["id"] for source in sources if source["activo"]]
        if scan_cols[1].button(
            "Escanear todas las fuentes activas",
            disabled=not active_source_ids,
            use_container_width=True,
        ):
            try:
                with st.spinner("Escaneando todas las fuentes activas..."):
                    results = run_source_scan(active_source_ids)
                scanned_files = sum(result["documents_found"] for result in results)
                st.success(
                    f"Escaneo global completado. Fuentes: {len(results)}. Archivos detectados: {scanned_files}."
                )
            except (psycopg.Error, ValueError, FileNotFoundError, OSError) as exc:
                st.error("No se pudo completar el escaneo global.")
                st.code(str(exc))
    else:
        st.info("Aun no hay fuentes registradas. Agrega una carpeta compartida para comenzar.")

    st.divider()
    st.subheader("Fuentes registradas")
    st.dataframe(sources, width="stretch")

    st.subheader("Ultimos documentos tecnicos indexados")
    st.dataframe(documents, width="stretch")

    st.subheader("Agentes de PCs autorizadas")
    st.dataframe(agents, width="stretch")

    st.subheader("Actividad tecnica reciente")
    st.dataframe(activity, width="stretch")

    st.subheader("Configuracion del agente por PC")
    st.code(
        "Variables sugeridas:\n"
        "WATCH_PATHS=Z:\\\\Proyectos;D:\\\\Trabajo\\\\Expedientes\n"
        "SCAN_INTERVAL_SECONDS=30\n"
        "WATCH_MAX_DEPTH=5\n"
        "AGENT_VERSION=1.0.0\n\n"
        "Ejecucion:\n"
        "python pc_activity_agent.py",
        language="bash",
    )


def main():
    st.title("LUNA")
    st.write(
        "Aplicacion lista para registrar proyectos, leer carpetas tecnicas de red y recibir "
        "actividad de PCs autorizadas."
    )

    try:
        init_db()
        db_ready = True
    except psycopg.Error as exc:
        db_ready = False
        st.error("No se pudo conectar a PostgreSQL.")
        st.code(str(exc))
        st.info(
            "Levanta la base con `docker compose up -d` dentro de la carpeta `luna/` "
            "o revisa las variables del archivo `.env`."
        )

    render_projects_panel(db_ready)
    render_learning_panel(db_ready)


if __name__ == "__main__":
    main()
