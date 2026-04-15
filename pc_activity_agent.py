from __future__ import annotations

import getpass
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import psycopg
from dotenv import load_dotenv


PROJECT_DIR = Path(__file__).resolve().parent
REPO_DIR = PROJECT_DIR.parent
sys.path.insert(0, str(REPO_DIR))

from luna.monitoring import (
    build_file_snapshot,
    detect_snapshot_changes,
    save_workstation_activity,
    upsert_agent_heartbeat,
)

IGNORED_LOCAL_ACCOUNTS = {
    "administrador",
    "administrator",
    "defaultaccount",
    "guest",
    "invitado",
    "wdagutilityaccount",
}


def load_environment():
    load_dotenv(PROJECT_DIR / ".env")
    load_dotenv(PROJECT_DIR / "app" / ".env")


def get_conn():
    return psycopg.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.getenv("DB_NAME", "ingenieria_db"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", "postgres"),
    )


def parse_watch_paths():
    raw_value = os.getenv("WATCH_PATHS", "")
    configured_paths = [item.strip() for item in raw_value.split(os.pathsep) if item.strip()]
    if configured_paths:
        return configured_paths

    use_default_paths = os.getenv("AGENT_DEFAULT_WATCH_PATHS", "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "si",
    }
    if not use_default_paths:
        return []

    home_dir = Path.home()
    candidates = [
        home_dir / "Desktop",
        home_dir / "Escritorio",
        home_dir / "Documents",
        home_dir / "Documentos",
        home_dir / "Downloads",
        home_dir / "Descargas",
        home_dir / "OneDrive",
    ]
    return [str(path) for path in candidates if path.exists()]


def load_powershell_json(command: str, timeout: int = 8):
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + command,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []

    if not result.stdout:
        return []

    try:
        data = json.loads(result.stdout)
    except ValueError:
        return []

    if isinstance(data, dict):
        return [data]
    return data if isinstance(data, list) else []


def collect_local_ip_addresses():
    addresses = set()
    try:
        for ip_address in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip_address.startswith(("127.", "169.254.")):
                addresses.add(ip_address)
    except OSError:
        pass
    return sorted(addresses)


def collect_local_windows_accounts():
    rows = load_powershell_json(
        "Get-LocalUser | Select-Object "
        "Name,Enabled,"
        "@{Name='LastLogon';Expression={ if ($_.LastLogon) { $_.LastLogon.ToString('s') } else { '' } }},"
        "@{Name='PasswordLastSet';Expression={ if ($_.PasswordLastSet) { $_.PasswordLastSet.ToString('s') } else { '' } }} "
        "| ConvertTo-Json -Compress",
        timeout=8,
    )

    accounts = []
    for row in rows:
        account_name = (row.get("Name") or "").strip()
        if not account_name:
            continue
        account_key = account_name.lower()
        if account_key in IGNORED_LOCAL_ACCOUNTS or account_key.startswith("codexsandbox"):
            continue

        enabled = bool(row.get("Enabled"))
        accounts.append(
            {
                "cuenta": account_name,
                "estado": "habilitada" if enabled else "deshabilitada",
                "ultimo_inicio_sesion": row.get("LastLogon") or "",
                "password_last_set": row.get("PasswordLastSet") or "",
            }
        )

    enabled_accounts = sorted(account["cuenta"] for account in accounts if account["estado"] == "habilitada")
    disabled_accounts = sorted(account["cuenta"] for account in accounts if account["estado"] == "deshabilitada")
    last_logons = sorted(
        account["ultimo_inicio_sesion"]
        for account in accounts
        if account.get("ultimo_inicio_sesion")
    )

    return {
        "cuentas_locales_total": len(accounts),
        "cuentas_locales_activas": len(enabled_accounts),
        "cuentas_locales_inactivas": len(disabled_accounts),
        "cuentas_locales_activas_lista": enabled_accounts,
        "cuentas_locales_inactivas_lista": disabled_accounts,
        "cuentas_locales": accounts,
        "ultimo_inicio_sesion_local": last_logons[-1] if last_logons else "",
        "cuentas_locales_source": "Get-LocalUser" if accounts else "no_disponible",
    }


def collect_visible_windows(max_windows: int = 30):
    rows = load_powershell_json(
        "Get-Process | "
        "Where-Object { $_.MainWindowTitle -and $_.MainWindowTitle.Trim() -ne '' } | "
        "Select-Object ProcessName,Id,MainWindowTitle | "
        "Sort-Object ProcessName,MainWindowTitle | "
        "Select-Object -First "
        + str(max_windows)
        + " | ConvertTo-Json -Compress",
        timeout=8,
    )

    windows = []
    for row in rows:
        process_name = (row.get("ProcessName") or "").strip()
        title = (row.get("MainWindowTitle") or "").strip()
        if not process_name or not title:
            continue
        windows.append(
            {
                "programa": process_name,
                "titulo": title[:180],
                "pid": row.get("Id") or "",
            }
        )

    return windows


def collect_active_window():
    rows = load_powershell_json(
        "Add-Type @'\n"
        "using System;\n"
        "using System.Text;\n"
        "using System.Runtime.InteropServices;\n"
        "public class Win32ActiveWindow {\n"
        "  [DllImport(\"user32.dll\")] public static extern IntPtr GetForegroundWindow();\n"
        "  [DllImport(\"user32.dll\")] public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);\n"
        "  [DllImport(\"user32.dll\")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);\n"
        "}\n"
        "'@; "
        "$handle = [Win32ActiveWindow]::GetForegroundWindow(); "
        "$buffer = New-Object System.Text.StringBuilder 512; "
        "[void][Win32ActiveWindow]::GetWindowText($handle, $buffer, $buffer.Capacity); "
        "$processId = 0; "
        "[void][Win32ActiveWindow]::GetWindowThreadProcessId($handle, [ref]$processId); "
        "$process = Get-Process -Id $processId -ErrorAction SilentlyContinue; "
        "[pscustomobject]@{ ProcessName = if ($process) { $process.ProcessName } else { '' }; "
        "Id = $processId; MainWindowTitle = $buffer.ToString() } | ConvertTo-Json -Compress",
        timeout=8,
    )
    if not rows:
        return {}

    row = rows[0]
    process_name = (row.get("ProcessName") or "").strip()
    title = (row.get("MainWindowTitle") or "").strip()
    if not process_name and not title:
        return {}

    return {
        "programa": process_name,
        "titulo": title[:180],
        "pid": row.get("Id") or "",
    }


def collect_work_context():
    report_windows = os.getenv("AGENT_REPORT_VISIBLE_WINDOWS", "1").strip().lower() in {"1", "true", "yes", "si"}
    report_browser_titles = os.getenv("AGENT_REPORT_BROWSER_TITLES", "1").strip().lower() in {"1", "true", "yes", "si"}
    max_windows = int(os.getenv("AGENT_MAX_VISIBLE_WINDOWS", "30"))
    engineering_names = {
        item.strip().lower()
        for item in os.getenv(
            "ENGINEERING_APP_NAMES",
            "acad;autocad;revit;revitworker;sketchup;layout;etabs;safe;sap2000;"
            "civil3d;robot;tekla;navisworks;bluebeam;acrobat;excel;winword;msproject",
        ).split(";")
        if item.strip()
    }
    browser_names = {"chrome", "msedge", "firefox", "iexplore", "brave", "opera"}

    active_window = collect_active_window()
    visible_windows = collect_visible_windows(max_windows=max_windows) if report_windows else []
    visible_apps = sorted({window["programa"] for window in visible_windows if window.get("programa")})
    engineering_apps = sorted(
        {
            window["programa"]
            for window in visible_windows
            if window.get("programa", "").lower() in engineering_names
        }
    )
    browser_windows = [
        {
            "navegador": window["programa"],
            "titulo": window["titulo"],
        }
        for window in visible_windows
        if report_browser_titles and window.get("programa", "").lower() in browser_names
    ]

    return {
        "programa_activo": active_window.get("programa", ""),
        "ventana_activa": active_window.get("titulo", ""),
        "actividad_actual": (
            f"{active_window.get('programa', '')}: {active_window.get('titulo', '')}"
            if active_window
            else ""
        ),
        "programas_visibles": visible_apps,
        "programas_ingenieria": engineering_apps,
        "ventanas_visibles": visible_windows,
        "navegadores_ventanas": browser_windows,
        "paginas_visibles": [window["titulo"] for window in browser_windows],
        "work_context_source": "foreground_window+visible_windows" if report_windows else "foreground_window",
    }


def summarize_current_work_files(snapshot, limit: int | None = None):
    if limit is None:
        try:
            limit = int(os.getenv("AGENT_MAX_CONTENT_FILES", "500"))
        except ValueError:
            limit = 500

    files = sorted(
        snapshot.values(),
        key=lambda item: item.get("modified_at") or "",
        reverse=True,
    )
    return [
        {
            "proyecto": item.get("proyecto") or "",
            "archivo": item.get("nombre_archivo") or Path(item.get("ruta", "")).name,
            "extension": item.get("extension") or "",
            "ruta": item.get("ruta") or "",
            "modificado": str(item.get("modified_at") or ""),
            "tamano_bytes": item.get("tamano_bytes") or 0,
        }
        for item in files[:limit]
    ]


def collect_windows_user_sessions(current_user: str):
    active_states = {"active", "activo"}
    inactive_states = {
        "disc",
        "desconectado",
        "descon.",
        "desco",
        "listen",
        "escuchar",
        "idle",
    }
    sessions = []

    try:
        result = subprocess.run(
            ["quser"],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="cp850",
            errors="replace",
            shell=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        result = None

    if result and result.stdout:
        for raw_line in result.stdout.splitlines()[1:]:
            line = raw_line.strip().lstrip(">").strip()
            if not line:
                continue

            tokens = line.split()
            if not tokens:
                continue

            user_name = tokens[0]
            state = ""
            for token in tokens[1:]:
                normalized = token.strip().strip(".").lower()
                if normalized in active_states or normalized in inactive_states:
                    state = normalized
                    break

            if not state:
                state = "desconocido"

            sessions.append({"usuario": user_name, "estado": state})

    if not sessions:
        sessions = [{"usuario": current_user, "estado": "activo"}]
        source = "fallback_usuario_actual"
    else:
        source = "quser"

    active_users = sorted(
        {
            session["usuario"]
            for session in sessions
            if session["estado"] in active_states
        }
    )
    inactive_users = sorted(
        {
            session["usuario"]
            for session in sessions
            if session["estado"] not in active_states
        }
    )

    return {
        "usuarios_activos": len(active_users),
        "usuarios_inactivos": len(inactive_users),
        "usuarios_total": len(set(active_users + inactive_users)),
        "usuarios_activos_lista": active_users,
        "usuarios_inactivos_lista": inactive_users,
        "sesiones": sessions,
        "session_source": source,
    }


def main():
    load_environment()

    watch_paths = parse_watch_paths()

    interval_seconds = int(os.getenv("SCAN_INTERVAL_SECONDS", "30"))
    max_depth = int(os.getenv("WATCH_MAX_DEPTH", "5"))
    agent_version = os.getenv("AGENT_VERSION", "1.0.0")
    run_once = os.getenv("AGENT_RUN_ONCE", "0") == "1"

    workstation_name = os.getenv("AGENT_NAME", socket.gethostname())
    workstation_user = os.getenv("AGENT_USER", getpass.getuser())

    previous_snapshot = build_file_snapshot(watch_paths, max_depth=max_depth) if watch_paths else {}

    print(f"[agent] equipo={workstation_name} usuario={workstation_user}")
    print(f"[agent] rutas vigiladas={watch_paths or 'sin carpetas; solo usuarios y actividad visible'}")

    while True:
        current_snapshot = build_file_snapshot(watch_paths, max_depth=max_depth) if watch_paths else {}
        changes = detect_snapshot_changes(previous_snapshot, current_snapshot)

        try:
            with get_conn() as conn:
                upsert_agent_heartbeat(
                    conn,
                    equipo=workstation_name,
                    usuario_pc=workstation_user,
                    version_agente=agent_version,
                    rutas_vigiladas=watch_paths,
                    metadata={
                        "interval_seconds": interval_seconds,
                        "max_depth": max_depth,
                        "ip_addresses": collect_local_ip_addresses(),
                        "contenido_actual": summarize_current_work_files(current_snapshot),
                        **collect_windows_user_sessions(workstation_user),
                        **collect_local_windows_accounts(),
                        **collect_work_context(),
                    },
                )

                for change in changes:
                    path_key = change["ruta"].lower()
                    payload = current_snapshot.get(path_key) or previous_snapshot.get(path_key) or {}
                    save_workstation_activity(
                        conn,
                        equipo=workstation_name,
                        usuario_pc=workstation_user,
                        accion=change["accion"],
                        ruta_archivo=change["ruta"],
                        extension=payload.get("extension", ""),
                        proyecto=payload.get("proyecto", ""),
                        details=payload,
                    )
        except psycopg.Error as exc:
            print(f"[agent] error de base de datos: {exc}")

        if changes:
            print(f"[agent] cambios detectados={len(changes)}")

        previous_snapshot = current_snapshot

        if run_once:
            break

        time.sleep(interval_seconds)


if __name__ == "__main__":
    main()
