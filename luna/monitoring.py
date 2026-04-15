from __future__ import annotations

import binascii
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path


SUPPORTED_TECHNICAL_SUFFIXES = {
    ".dwg",
    ".dxf",
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".xlsm",
    ".csv",
    ".txt",
    ".bak",
    ".s2k",
    ".f2k",
    ".edb",
    ".ifc",
    ".rvt",
    ".rfa",
    ".rar",
    ".zip",
    ".7z",
    ".jpg",
    ".jpeg",
    ".png",
}


def init_monitoring_db(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS network_sources (
                id SERIAL PRIMARY KEY,
                nombre TEXT NOT NULL,
                ruta TEXT NOT NULL UNIQUE,
                max_depth INTEGER NOT NULL DEFAULT 4,
                activo BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT now(),
                last_scan_at TIMESTAMP
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS technical_documents (
                id BIGSERIAL PRIMARY KEY,
                fuente_id INTEGER REFERENCES network_sources(id) ON DELETE CASCADE,
                proyecto TEXT,
                nombre_archivo TEXT NOT NULL,
                ruta TEXT NOT NULL UNIQUE,
                extension TEXT NOT NULL,
                tamano_bytes BIGINT NOT NULL,
                modified_at TIMESTAMP NOT NULL,
                fingerprint TEXT NOT NULL,
                estado TEXT NOT NULL DEFAULT 'activo',
                last_seen_at TIMESTAMP NOT NULL DEFAULT now(),
                metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS workstation_activity (
                id BIGSERIAL PRIMARY KEY,
                equipo TEXT NOT NULL,
                usuario_pc TEXT,
                accion TEXT NOT NULL,
                ruta_archivo TEXT NOT NULL,
                extension TEXT,
                proyecto TEXT,
                detalles_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                event_at TIMESTAMP NOT NULL DEFAULT now()
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_heartbeats (
                equipo TEXT PRIMARY KEY,
                usuario_pc TEXT,
                version_agente TEXT,
                rutas_vigiladas JSONB NOT NULL DEFAULT '[]'::jsonb,
                metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                last_seen_at TIMESTAMP NOT NULL DEFAULT now()
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS managed_computers (
                computer_key TEXT PRIMARY KEY,
                equipo TEXT NOT NULL DEFAULT '',
                ip TEXT NOT NULL DEFAULT '',
                mac TEXT NOT NULL DEFAULT '',
                origen TEXT NOT NULL DEFAULT '',
                rol TEXT NOT NULL DEFAULT 'Por clasificar',
                entregar_a_ia BOOLEAN NOT NULL DEFAULT TRUE,
                monitorear_actividad BOOLEAN NOT NULL DEFAULT TRUE,
                permitir_paginas_visibles BOOLEAN NOT NULL DEFAULT TRUE,
                prioridad INTEGER NOT NULL DEFAULT 3,
                notas TEXT NOT NULL DEFAULT '',
                estado TEXT NOT NULL DEFAULT 'administrada',
                metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMP DEFAULT now(),
                updated_at TIMESTAMP DEFAULT now(),
                last_seen_at TIMESTAMP
            );
            """
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_managed_computers_entregar ON managed_computers (entregar_a_ia);"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_managed_computers_estado ON managed_computers (estado);"
        )
    conn.commit()


def is_supported_technical_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in SUPPORTED_TECHNICAL_SUFFIXES and not path.name.startswith("~$")


def normalize_scan_path(raw_path: str) -> str:
    return os.path.expandvars(raw_path.strip().strip('"'))


def infer_project_name(file_path: Path, root_path: Path) -> str:
    try:
        relative = file_path.relative_to(root_path)
    except ValueError:
        return file_path.parent.name or root_path.name

    if not relative.parts:
        return root_path.name
    return relative.parts[0]


def document_fingerprint(path: Path, stat_result) -> str:
    raw = f"{path.resolve()}|{stat_result.st_size}|{stat_result.st_mtime_ns}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_unc_path(raw_path: str) -> bool:
    return str(raw_path or "").strip().startswith("\\\\")


def split_unc_path(raw_path: str):
    parts = [part for part in str(raw_path or "").strip().strip("\\").split("\\") if part]
    if len(parts) < 2:
        return "", "", ""
    return parts[0], parts[1], "/".join(parts[2:])


def smbclient_auth_args():
    auth_user = os.getenv("LUNA_SMB_USER", "").strip()
    auth_password = os.getenv("LUNA_SMB_PASSWORD", "")
    if auth_user:
        return ["-U", f"{auth_user}%{auth_password}"]
    return ["-N"]


def smb_document_fingerprint(remote_path: str, size: int, modified_at: datetime) -> str:
    raw = f"{remote_path}|{size}|{modified_at.isoformat()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def parse_smbclient_ls_documents(output: str, server: str, share: str, root_subdir: str = "", max_depth: int | None = 4):
    documents = []
    current_dir = root_subdir.strip("/\\")
    root_prefix = current_dir.lower()

    for raw_line in output.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("\\"):
            current_dir = stripped.strip("\\").replace("\\", "/").strip("/")
            if root_prefix and current_dir.lower().startswith(root_prefix):
                current_dir = current_dir[len(root_prefix) :].strip("/")
            continue

        name = ""
        size = 0
        modified_at = datetime.now()
        is_dir = False
        if "|" in stripped:
            parts = [part.strip() for part in stripped.split("|")]
            kind = parts[0].lower()
            if kind in {"dir", "directory"}:
                is_dir = True
            if kind in {"file", "dir", "directory"} and len(parts) >= 2:
                name = parts[1]
                for part in parts[2:]:
                    if str(part).isdigit():
                        size = int(part)
                        break
            else:
                continue
        else:
            match = re.match(r"^\s*(?P<name>.+?)\s+(?P<attrs>[ADHRS]+)\s+(?P<size>\d+)\s+(?P<date>\w{3}\s+.+)$", line)
            if not match:
                continue
            name = match.group("name").strip()
            is_dir = "D" in match.group("attrs")
            size = int(match.group("size"))

        if not name or name in {".", ".."} or is_dir or name.startswith("~$"):
            continue
        suffix = Path(name).suffix.lower()
        if suffix not in SUPPORTED_TECHNICAL_SUFFIXES:
            continue

        relative_parent = current_dir or "."
        parent_depth = 0 if relative_parent == "." else len([part for part in relative_parent.split("/") if part])
        if max_depth is not None and parent_depth > max_depth:
            continue

        remote_parent = "\\".join(part for part in [f"\\\\{server}\\{share}", current_dir.replace("/", "\\")] if part)
        remote_path = f"{remote_parent}\\{name}" if remote_parent else name
        documents.append(
            {
                "nombre_archivo": name,
                "ruta": remote_path,
                "extension": suffix,
                "tamano_bytes": size,
                "modified_at": modified_at,
                "fingerprint": smb_document_fingerprint(remote_path, size, modified_at),
                "proyecto": relative_parent.split("/")[0] if relative_parent != "." else share,
                "metadata": {
                    "root_path": f"\\\\{server}\\{share}",
                    "relative_parent": relative_parent,
                    "origen": "smbclient",
                },
            }
        )

    documents.sort(key=lambda item: item["modified_at"], reverse=True)
    return documents


def scan_smb_network_source(root_path: str, max_depth: int | None = 4):
    if not _command_exists("smbclient"):
        raise FileNotFoundError("No se puede leer la ruta SMB: falta smbclient dentro del entorno LUNA.")

    server, share, root_subdir = split_unc_path(root_path)
    if not server or not share:
        raise FileNotFoundError(f"Ruta SMB invalida: {root_path}")

    remote = f"//{server}/{share}"
    browse_command = "recurse; ls"
    if root_subdir:
        browse_command = f'cd "{root_subdir}"; recurse; ls'

    commands = [
        ["smbclient", remote, *smbclient_auth_args(), "-m", "SMB3", "-c", browse_command],
        ["smbclient", remote, *smbclient_auth_args(), "-c", browse_command],
    ]
    for command in commands:
        output = _run_command(command, timeout=45)
        documents = parse_smbclient_ls_documents(output, server, share, root_subdir=root_subdir, max_depth=max_depth)
        if documents:
            return documents

    return []


def iter_technical_files(root_path: Path, max_depth: int | None = 4):
    if not root_path.exists():
        return

    root_depth = len(root_path.parts)
    stack = [root_path]

    while stack:
        current = stack.pop()
        try:
            entries = sorted(current.iterdir(), key=lambda item: item.name.lower())
        except OSError:
            continue

        for entry in entries:
            if entry.is_dir():
                current_depth = len(entry.parts) - root_depth
                if max_depth is None or current_depth <= max_depth:
                    stack.append(entry)
                continue

            if is_supported_technical_file(entry):
                yield entry


def scan_network_source(root_path: str, max_depth: int | None = 4):
    normalized_path = normalize_scan_path(root_path)
    if is_unc_path(normalized_path):
        return scan_smb_network_source(normalized_path, max_depth=max_depth)

    base_path = Path(normalized_path)

    if not base_path.exists():
        raise FileNotFoundError(f"No se encontro la ruta: {normalized_path}")

    documents = []
    for file_path in iter_technical_files(base_path, max_depth=max_depth):
        try:
            stat_result = file_path.stat()
        except OSError:
            continue

        documents.append(
            {
                "nombre_archivo": file_path.name,
                "ruta": str(file_path.resolve()),
                "extension": file_path.suffix.lower(),
                "tamano_bytes": stat_result.st_size,
                "modified_at": datetime.fromtimestamp(stat_result.st_mtime),
                "fingerprint": document_fingerprint(file_path, stat_result),
                "proyecto": infer_project_name(file_path, base_path),
                "metadata": {
                    "root_path": normalized_path,
                    "relative_parent": str(file_path.parent.relative_to(base_path)) if file_path.parent != base_path else ".",
                },
            }
        )

    documents.sort(key=lambda item: item["modified_at"], reverse=True)
    return documents


def build_file_snapshot(root_paths, max_depth: int | None = 4):
    snapshot = {}
    for raw_root in root_paths:
        normalized_root = normalize_scan_path(raw_root)
        if not is_unc_path(normalized_root):
            base_path = Path(normalized_root)
            if not base_path.exists():
                continue

        for document in scan_network_source(normalized_root, max_depth=max_depth):
            snapshot[document["ruta"].lower()] = {
                **document,
                "root_path": normalized_root,
            }
    return snapshot


def detect_snapshot_changes(previous_snapshot, current_snapshot):
    events = []

    previous_keys = set(previous_snapshot)
    current_keys = set(current_snapshot)

    for path_key in sorted(current_keys - previous_keys):
        events.append({"accion": "created", "ruta": current_snapshot[path_key]["ruta"]})

    for path_key in sorted(previous_keys & current_keys):
        previous_doc = previous_snapshot[path_key]
        current_doc = current_snapshot[path_key]
        if previous_doc["fingerprint"] != current_doc["fingerprint"]:
            events.append({"accion": "modified", "ruta": current_doc["ruta"]})

    for path_key in sorted(previous_keys - current_keys):
        events.append({"accion": "deleted", "ruta": previous_snapshot[path_key]["ruta"]})

    return events


def upsert_network_source(conn, nombre: str, ruta: str, max_depth: int = 4, activo: bool = True):
    normalized_path = normalize_scan_path(ruta)
    stored_depth = 999 if max_depth is None else int(max_depth)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO network_sources (nombre, ruta, max_depth, activo)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (ruta)
            DO UPDATE SET
                nombre = EXCLUDED.nombre,
                max_depth = EXCLUDED.max_depth,
                activo = EXCLUDED.activo
            RETURNING id;
            """,
            (nombre.strip(), normalized_path, stored_depth, bool(activo)),
        )
        source_id = cur.fetchone()[0]
    conn.commit()
    return source_id


def load_network_sources(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, nombre, ruta, max_depth, activo, created_at, last_scan_at
            FROM network_sources
            ORDER BY activo DESC, nombre ASC;
            """
        )
        rows = cur.fetchall()

    return [
        {
            "id": row[0],
            "nombre": row[1],
            "ruta": row[2],
            "max_depth": row[3],
            "activo": row[4],
            "created_at": row[5],
            "last_scan_at": row[6],
        }
        for row in rows
    ]


def ingest_network_source(conn, source_id: int):
    started_at = datetime.now()

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, nombre, ruta, max_depth
            FROM network_sources
            WHERE id = %s AND activo = TRUE;
            """,
            (source_id,),
        )
        row = cur.fetchone()

    if not row:
        raise ValueError(f"No existe una fuente activa con id={source_id}")

    documents = scan_network_source(row[2], max_depth=row[3])

    with conn.cursor() as cur:
        cur.execute(
            "SELECT ruta, fingerprint FROM technical_documents WHERE fuente_id = %s;",
            (source_id,),
        )
        existing = {saved_row[0]: saved_row[1] for saved_row in cur.fetchall()}

        inserted_count = 0
        updated_count = 0
        unchanged_count = 0

        for document in documents:
            previous_fingerprint = existing.get(document["ruta"])
            if previous_fingerprint is None:
                inserted_count += 1
            elif previous_fingerprint != document["fingerprint"]:
                updated_count += 1
            else:
                unchanged_count += 1

            cur.execute(
                """
                INSERT INTO technical_documents (
                    fuente_id,
                    proyecto,
                    nombre_archivo,
                    ruta,
                    extension,
                    tamano_bytes,
                    modified_at,
                    fingerprint,
                    estado,
                    last_seen_at,
                    metadata_json
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, 'activo', %s, %s::jsonb
                )
                ON CONFLICT (ruta)
                DO UPDATE SET
                    fuente_id = EXCLUDED.fuente_id,
                    proyecto = EXCLUDED.proyecto,
                    nombre_archivo = EXCLUDED.nombre_archivo,
                    extension = EXCLUDED.extension,
                    tamano_bytes = EXCLUDED.tamano_bytes,
                    modified_at = EXCLUDED.modified_at,
                    fingerprint = EXCLUDED.fingerprint,
                    estado = 'activo',
                    last_seen_at = EXCLUDED.last_seen_at,
                    metadata_json = EXCLUDED.metadata_json;
                """,
                (
                    source_id,
                    document["proyecto"],
                    document["nombre_archivo"],
                    document["ruta"],
                    document["extension"],
                    document["tamano_bytes"],
                    document["modified_at"],
                    document["fingerprint"],
                    started_at,
                    json.dumps(document["metadata"]),
                ),
            )

        cur.execute(
            """
            UPDATE technical_documents
            SET estado = 'no_disponible'
            WHERE fuente_id = %s AND last_seen_at < %s;
            """,
            (source_id, started_at),
        )
        missing_count = cur.rowcount

        cur.execute(
            """
            UPDATE network_sources
            SET last_scan_at = %s
            WHERE id = %s;
            """,
            (started_at, source_id),
        )

    conn.commit()

    return {
        "source_id": source_id,
        "documents_found": len(documents),
        "inserted": inserted_count,
        "updated": updated_count,
        "unchanged": unchanged_count,
        "missing": missing_count,
        "scanned_at": started_at,
    }


def save_workstation_activity(
    conn,
    equipo: str,
    usuario_pc: str,
    accion: str,
    ruta_archivo: str,
    extension: str = "",
    proyecto: str = "",
    details=None,
    event_at: datetime | None = None,
):
    payload = json.dumps(details or {})
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO workstation_activity (
                equipo,
                usuario_pc,
                accion,
                ruta_archivo,
                extension,
                proyecto,
                detalles_json,
                event_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s);
            """,
            (
                equipo,
                usuario_pc,
                accion,
                ruta_archivo,
                extension,
                proyecto,
                payload,
                event_at or datetime.now(),
            ),
        )
    conn.commit()


def upsert_agent_heartbeat(
    conn,
    equipo: str,
    usuario_pc: str,
    version_agente: str,
    rutas_vigiladas,
    metadata=None,
):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO agent_heartbeats (
                equipo,
                usuario_pc,
                version_agente,
                rutas_vigiladas,
                metadata_json,
                last_seen_at
            )
            VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, %s)
            ON CONFLICT (equipo)
            DO UPDATE SET
                usuario_pc = EXCLUDED.usuario_pc,
                version_agente = EXCLUDED.version_agente,
                rutas_vigiladas = EXCLUDED.rutas_vigiladas,
                metadata_json = EXCLUDED.metadata_json,
                last_seen_at = EXCLUDED.last_seen_at;
            """,
            (
                equipo,
                usuario_pc,
                version_agente,
                json.dumps(list(rutas_vigiladas)),
                json.dumps(metadata or {}),
                datetime.now(),
            ),
        )
    conn.commit()


def _run_command(command, timeout: int = 8) -> str:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="cp850",
            errors="replace",
            shell=False,
        )
        return (result.stdout or "").strip()
    except (subprocess.TimeoutExpired, OSError):
        return ""


def _command_exists(command: str) -> bool:
    return shutil.which(command) is not None


def _tcp_port_open(ip_address: str, port: int, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((ip_address, port), timeout=timeout):
            return True
    except OSError:
        return False


def _scan_ipv4_port(network, port: int, max_hosts: int = 254):
    hosts = [str(host) for host in network.hosts()][:max_hosts]
    if not hosts:
        return []

    found = []
    with ThreadPoolExecutor(max_workers=min(64, len(hosts))) as executor:
        future_to_host = {
            executor.submit(_tcp_port_open, host, port): host
            for host in hosts
        }
        for future in as_completed(future_to_host):
            host = future_to_host[future]
            try:
                if future.result():
                    found.append(host)
            except OSError:
                continue

    return sorted(found, key=ipaddress.ip_address)


def _scan_ipv4_common_ports(network, max_hosts: int = 254):
    # Puertos tipicos de PCs Windows: SMB, RPC, RDP y WinRM.
    ports = [445, 139, 135, 3389, 5985]
    hosts = [str(host) for host in network.hosts()][:max_hosts]
    if not hosts:
        return {}

    results = {host: [] for host in hosts}
    checks = [(host, port) for host in hosts for port in ports]
    with ThreadPoolExecutor(max_workers=min(128, len(checks))) as executor:
        future_to_target = {
            executor.submit(_tcp_port_open, host, port): (host, port)
            for host, port in checks
        }
        for future in as_completed(future_to_target):
            host, port = future_to_target[future]
            try:
                if future.result():
                    results[host].append(port)
            except OSError:
                continue

    return {
        host: sorted(open_ports)
        for host, open_ports in results.items()
        if open_ports
    }


def _resolve_host_name(ip_address: str) -> str:
    try:
        host_name = socket.gethostbyaddr(ip_address)[0]
    except OSError:
        return ""
    return host_name.split(".")[0].strip()


def parse_net_view_servers(output: str):
    servers = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if line.startswith("\\\\"):
            servers.append(line.lstrip("\\"))
    return sorted(dict.fromkeys(servers))


def parse_net_view_shares(output: str):
    shares = []
    parsing = False

    for raw_line in output.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()

        if not stripped:
            continue
        if stripped.startswith("---"):
            parsing = True
            continue
        if not parsing:
            continue
        lowered = stripped.lower()
        if (
            lowered.startswith("se ha completado")
            or lowered.startswith("el comando se ha completado")
            or lowered.startswith("the command completed")
        ):
            break

        parts = stripped.split()
        if not parts:
            continue

        share_name = parts[0]
        if share_name.endswith("$"):
            continue

        shares.append(share_name)

    return sorted(dict.fromkeys(shares))


def _normalize_network_host(raw_host) -> str:
    if isinstance(raw_host, dict):
        raw_host = raw_host.get("equipo") or raw_host.get("ip") or raw_host.get("host")

    host = str(raw_host or "").strip()
    if host.startswith("\\\\"):
        parts = host.split("\\")
        if len(parts) > 2:
            host = parts[2]

    return host.strip("\\").strip()


def parse_smbclient_shares(output: str):
    shares = []

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        parts = line.split("|")
        if len(parts) >= 2 and parts[0].strip().lower() == "disk":
            share_name = parts[1].strip()
            if share_name and not share_name.endswith("$"):
                shares.append(share_name)
            continue

        if " Disk " in f" {line} ":
            share_name = line.split()[0]
            if share_name and not share_name.endswith("$") and share_name.lower() != "sharename":
                shares.append(share_name)

    return sorted(dict.fromkeys(shares))


def discover_smbclient_shares(server: str, timeout: int = 5):
    if not _command_exists("smbclient"):
        return []

    server = _normalize_network_host(server)
    if not server:
        return []

    auth_user = os.getenv("LUNA_SMB_USER", "").strip()
    auth_password = os.getenv("LUNA_SMB_PASSWORD", "")
    if auth_user:
        auth_args = ["-U", f"{auth_user}%{auth_password}"]
    else:
        auth_args = ["-N"]

    commands = [
        ["smbclient", "-L", f"//{server}", *auth_args, "-g", "-m", "SMB3"],
        ["smbclient", "-L", f"//{server}", *auth_args, "-g"],
    ]
    for command in commands:
        output = _run_command(command, timeout=timeout)
        shares = parse_smbclient_shares(output)
        if shares:
            return shares

    return []


def discover_visible_network_shares(max_servers: int = 20, target_hosts=None):
    discovered = []

    if _command_exists("powershell"):
        mapping_output = _run_command(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-SmbMapping | Select-Object LocalPath,RemotePath,Status | ConvertTo-Json -Compress",
            ],
            timeout=8,
        )
        if mapping_output:
            try:
                mappings = json.loads(mapping_output)
                if isinstance(mappings, dict):
                    mappings = [mappings]
                for mapping in mappings or []:
                    remote_path = (mapping.get("RemotePath") or "").strip()
                    if remote_path:
                        discovered.append(
                            {
                                "nombre": remote_path.split("\\")[-1] or remote_path,
                                "ruta": remote_path,
                                "host": remote_path.split("\\")[2] if remote_path.startswith("\\\\") and len(remote_path.split("\\")) > 2 else "",
                                "origen": "mapeado_windows",
                                "estado": mapping.get("Status") or "",
                            }
                        )
            except json.JSONDecodeError:
                pass

    if target_hosts is None:
        servers = []
        if _command_exists("cmd"):
            servers_output = _run_command(["cmd", "/c", "net view"], timeout=10)
            servers = parse_net_view_servers(servers_output)[:max_servers]
    else:
        servers = []
        seen_servers = set()
        for raw_host in target_hosts:
            server = _normalize_network_host(raw_host)
            if not server or server.lower() in seen_servers:
                continue
            seen_servers.add(server.lower())
            servers.append(server)
        servers = servers[:max_servers]

    share_timeout = 4 if target_hosts is not None else 6
    for server in servers:
        if _command_exists("cmd"):
            shares_output = _run_command(["cmd", "/c", "net view", f"\\\\{server}"], timeout=share_timeout)
            share_names = parse_net_view_shares(shares_output)
            origin = "red_local_visible"
        else:
            share_names = discover_smbclient_shares(server, timeout=share_timeout)
            origin = "smbclient_docker"

        for share_name in share_names:
            discovered.append(
                {
                    "nombre": f"{server}-{share_name}",
                    "ruta": f"\\\\{server}\\{share_name}",
                    "host": server,
                    "origen": origin,
                    "estado": "visible",
                }
            )

    deduped = {}
    for item in discovered:
        deduped[item["ruta"].lower()] = item

    return sorted(deduped.values(), key=lambda item: (item["host"].lower(), item["ruta"].lower()))


def _load_powershell_json(command: str, timeout: int = 8):
    output = _run_command(
        ["powershell", "-NoProfile", "-Command", command],
        timeout=timeout,
    )
    if not output:
        return []

    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return []

    if isinstance(data, dict):
        return [data]
    return data if isinstance(data, list) else []


class RouterOSApiClient:
    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        port: int = 8728,
        use_ssl: bool = False,
        timeout: int = 8,
    ):
        self.host = host
        self.username = username
        self.password = password
        self.port = int(port)
        self.use_ssl = use_ssl
        self.timeout = timeout
        self.sock = None

    def __enter__(self):
        self.connect()
        self.login()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()

    def connect(self):
        raw_socket = socket.create_connection((self.host, self.port), timeout=self.timeout)
        raw_socket.settimeout(self.timeout)
        if self.use_ssl:
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            self.sock = context.wrap_socket(raw_socket, server_hostname=self.host)
        else:
            self.sock = raw_socket

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def _read_exact(self, length: int) -> bytes:
        chunks = []
        remaining = length
        while remaining > 0:
            chunk = self.sock.recv(remaining)
            if not chunk:
                raise ConnectionError("Conexion MikroTik cerrada inesperadamente.")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    @staticmethod
    def _encode_length(length: int) -> bytes:
        if length < 0x80:
            return bytes([length])
        if length < 0x4000:
            return (length | 0x8000).to_bytes(2, "big")
        if length < 0x200000:
            return (length | 0xC00000).to_bytes(3, "big")
        if length < 0x10000000:
            return (length | 0xE0000000).to_bytes(4, "big")
        return b"\xF0" + length.to_bytes(4, "big")

    def _read_length(self) -> int:
        first = self._read_exact(1)[0]
        if (first & 0x80) == 0:
            return first
        if (first & 0xC0) == 0x80:
            return ((first & ~0xC0) << 8) + self._read_exact(1)[0]
        if (first & 0xE0) == 0xC0:
            return ((first & ~0xE0) << 16) + int.from_bytes(self._read_exact(2), "big")
        if (first & 0xF0) == 0xE0:
            return ((first & ~0xF0) << 24) + int.from_bytes(self._read_exact(3), "big")
        return int.from_bytes(self._read_exact(4), "big")

    def _write_word(self, word: str):
        payload = word.encode("utf-8")
        self.sock.sendall(self._encode_length(len(payload)) + payload)

    def _read_word(self) -> str:
        length = self._read_length()
        if length == 0:
            return ""
        return self._read_exact(length).decode("utf-8", errors="replace")

    def _write_sentence(self, words):
        for word in words:
            self._write_word(word)
        self._write_word("")

    def _read_sentence(self):
        words = []
        while True:
            word = self._read_word()
            if not word:
                return words
            words.append(word)

    @staticmethod
    def _parse_sentence(words):
        if not words:
            return {"__type": ""}

        payload = {"__type": words[0]}
        for word in words[1:]:
            if word.startswith("="):
                key, _, value = word[1:].partition("=")
                payload[key] = value
            else:
                payload.setdefault("__raw", []).append(word)
        return payload

    def talk(self, command: str, attrs=None, allow_errors: bool = False):
        words = [command]
        for key, value in (attrs or {}).items():
            if value is not None:
                words.append(f"={key}={value}")
        self._write_sentence(words)

        responses = []
        while True:
            sentence = self._parse_sentence(self._read_sentence())
            responses.append(sentence)
            sentence_type = sentence.get("__type")
            if sentence_type in {"!trap", "!fatal"} and not allow_errors:
                message = sentence.get("message") or sentence.get("category") or sentence_type
                raise ConnectionError(f"MikroTik API: {message}")
            if sentence_type in {"!done", "!trap", "!fatal"}:
                return responses

    def login(self):
        modern = self.talk(
            "/login",
            {"name": self.username, "password": self.password},
            allow_errors=True,
        )
        if modern[-1].get("__type") == "!done":
            return

        legacy_challenge = self.talk("/login", allow_errors=True)
        challenge = legacy_challenge[-1].get("ret")
        if not challenge:
            message = modern[-1].get("message") or "No se pudo iniciar sesion en MikroTik."
            raise ConnectionError(f"MikroTik API: {message}")

        response = "00" + hashlib.md5(
            b"\x00" + self.password.encode("utf-8") + binascii.unhexlify(challenge)
        ).hexdigest()
        legacy = self.talk(
            "/login",
            {"name": self.username, "response": response},
            allow_errors=True,
        )
        if legacy[-1].get("__type") != "!done":
            message = legacy[-1].get("message") or "Usuario o contrasena MikroTik invalido."
            raise ConnectionError(f"MikroTik API: {message}")

    def print_path(self, path: str, proplist: str):
        responses = self.talk(f"{path}/print", {".proplist": proplist})
        return [row for row in responses if row.get("__type") == "!re"]


def _ip_in_network(ip_address: str, network) -> bool:
    try:
        return ipaddress.ip_address(ip_address) in network
    except ValueError:
        return False


def describe_gateway_network(gateway_ip: str, prefix_length: int = 24, max_network_hosts: int = 254):
    gateway = ipaddress.ip_address((gateway_ip or "").strip())
    if gateway.version != 4:
        raise ValueError("Solo se admite gateway IPv4 para la red local.")

    prefix = int(prefix_length or 24)
    network = ipaddress.ip_network(f"{gateway}/{prefix}", strict=False)
    if network.num_addresses > max_network_hosts + 2:
        network = ipaddress.ip_network(f"{gateway}/24", strict=False)

    return {
        "red": str(network),
        "gateway": str(gateway),
        "ip_local": str(gateway),
        "interfaz": "MikroTik / gateway configurado",
        "hosts_estimados": max(0, network.num_addresses - 2),
        "origen": "gateway_mikrotik",
    }


def _routeros_bool(value) -> bool:
    return str(value or "").strip().lower() in {"true", "yes", "1"}


def _network_hosts_estimate(network) -> int:
    return max(0, network.num_addresses - 2) if network.version == 4 else 0


def _add_mikrotik_network(networks, network, payload):
    key = str(network)
    current = networks.get(key, {})
    merged = {
        **current,
        "red": key,
        "hosts_estimados": _network_hosts_estimate(network),
        **{field: value for field, value in payload.items() if value not in (None, "")},
    }
    if current.get("origen") and payload.get("origen"):
        merged["origen"] = _append_unique(current["origen"], payload["origen"])
    networks[key] = merged


def merge_mikrotik_api_networks(gateway_ip: str, prefix_length: int = 24, ip_addresses=None, dhcp_networks=None):
    fallback = describe_gateway_network(gateway_ip, prefix_length)
    networks = {}
    _add_mikrotik_networks_fallback = ipaddress.ip_network(fallback["red"], strict=False)
    _add_mikrotik_network(
        networks,
        _add_mikrotik_networks_fallback,
        {
            "gateway": fallback["gateway"],
            "ip_router": fallback["gateway"],
            "interfaz": "gateway configurado",
            "origen": "gateway_mikrotik",
            "estado": "referencia",
        },
    )

    for row in ip_addresses or []:
        if _routeros_bool(row.get("disabled")):
            continue

        address = (row.get("address") or "").strip()
        if not address:
            continue
        try:
            interface_address = ipaddress.ip_interface(address)
        except ValueError:
            continue

        _add_mikrotik_network(
            networks,
            interface_address.network,
            {
                "gateway": str(interface_address.ip),
                "ip_router": str(interface_address.ip),
                "interfaz": row.get("interface") or "",
                "origen": "mikrotik_ip_address",
                "estado": "activa",
                "comentario": row.get("comment") or "",
            },
        )

    for row in dhcp_networks or []:
        address = (row.get("address") or "").strip()
        if not address:
            continue
        try:
            network = ipaddress.ip_network(address, strict=False)
        except ValueError:
            continue

        _add_mikrotik_network(
            networks,
            network,
            {
                "gateway": row.get("gateway") or "",
                "interfaz": row.get("interface") or "",
                "origen": "mikrotik_dhcp_network",
                "estado": "dhcp",
                "dns": row.get("dns-server") or "",
                "comentario": row.get("comment") or "",
            },
        )

    return sorted(
        networks.values(),
        key=lambda item: (
            ipaddress.ip_network(item["red"], strict=False).network_address,
            item.get("interfaz") or "",
        ),
    )


def discover_mikrotik_api_networks(
    host: str,
    username: str,
    password: str,
    port: int = 8728,
    use_ssl: bool = False,
    prefix_length: int = 24,
    timeout: int = 8,
):
    with RouterOSApiClient(
        host=host,
        username=username,
        password=password,
        port=port,
        use_ssl=use_ssl,
        timeout=timeout,
    ) as client:
        ip_addresses = client.print_path(
            "/ip/address",
            "address,network,interface,disabled,comment",
        )
        dhcp_networks = client.print_path(
            "/ip/dhcp-server/network",
            "address,gateway,dns-server,comment",
        )

    return merge_mikrotik_api_networks(
        host,
        prefix_length=prefix_length,
        ip_addresses=ip_addresses,
        dhcp_networks=dhcp_networks,
    )


def _ping_ipv4_network(network, max_hosts: int = 254):
    hosts = [str(host) for host in network.hosts()][:max_hosts]
    if not hosts:
        return []

    rows = []
    if _command_exists("powershell"):
        targets = ", ".join(f"'{host}'" for host in hosts)
        rows = _load_powershell_json(
            "$targets = @("
            + targets
            + "); "
            + "Test-Connection -ComputerName $targets -Count 1 -ErrorAction SilentlyContinue -ThrottleLimit 64 | "
            + "ForEach-Object { "
            + "$ip = ''; "
            + "if ($_.IPV4Address) { $ip = $_.IPV4Address.IPAddressToString } "
            + "elseif ($_.ProtocolAddress) { $ip = $_.ProtocolAddress } "
            + "elseif ($_.Address -match '^\\d+\\.\\d+\\.\\d+\\.\\d+$') { $ip = $_.Address }; "
            + "[pscustomobject]@{ IPAddress = $ip; HostName = $_.Address; ResponseTime = $_.ResponseTime } "
            + "} | ConvertTo-Json -Compress",
            timeout=35,
        )

    active_hosts = []
    for row in rows:
        ip_address = (row.get("IPAddress") or "").strip()
        host_name = (row.get("HostName") or "").strip()
        if not ip_address:
            continue

        equipo = ""
        if host_name and host_name.lower() != ip_address.lower():
            equipo = host_name.split(".")[0]

        active_hosts.append(
            {
                "ip": ip_address,
                "equipo": equipo,
                "mac": "",
                "estado_red": "Reachable",
                "interfaz": "",
                "origen": "ping_red_mikrotik",
                "tiempo_respuesta_ms": row.get("ResponseTime") or "",
            }
        )

    if not rows and not _command_exists("powershell"):
        for ip_address, open_ports in _scan_ipv4_common_ports(network, max_hosts=max_hosts).items():
            active_hosts.append(
                {
                    "ip": ip_address,
                    "equipo": _resolve_host_name(ip_address),
                    "mac": "",
                    "estado_red": "Puertos visibles: " + ", ".join(str(port) for port in open_ports),
                    "interfaz": "",
                    "origen": "escaneo_profundo_red_mikrotik",
                    "puertos_abiertos": open_ports,
                    "tiempo_respuesta_ms": "",
                }
            )

    return active_hosts


def discover_local_ipv4_networks(max_network_hosts: int = 254):
    rows = _load_powershell_json(
        "Get-NetIPAddress -AddressFamily IPv4 | "
        "Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254*' } | "
        "Select-Object IPAddress,PrefixLength,InterfaceAlias | ConvertTo-Json -Compress",
        timeout=8,
    )

    networks = []
    seen = set()
    for row in rows:
        ip_address = row.get("IPAddress")
        prefix_length = int(row.get("PrefixLength") or 24)
        if not ip_address:
            continue

        try:
            network = ipaddress.ip_network(f"{ip_address}/{prefix_length}", strict=False)
        except ValueError:
            continue

        if network.num_addresses > max_network_hosts + 2:
            network = ipaddress.ip_network(f"{ip_address}/24", strict=False)

        key = str(network)
        if key in seen:
            continue
        seen.add(key)
        networks.append(
            {
                "red": key,
                "ip_local": ip_address,
                "interfaz": row.get("InterfaceAlias") or "",
                "hosts_estimados": max(0, network.num_addresses - 2),
            }
        )

    return networks


def discover_active_lan_computers(max_servers: int = 50):
    computers = {}

    neighbors = _load_powershell_json(
        "Get-NetNeighbor -AddressFamily IPv4 | "
        "Where-Object { $_.IPAddress -notlike '224.*' -and $_.IPAddress -notlike '239.*' -and "
        "$_.IPAddress -notlike '255.*' -and $_.LinkLayerAddress -ne $null } | "
        "Select-Object IPAddress,LinkLayerAddress,State,InterfaceAlias | ConvertTo-Json -Compress",
        timeout=10,
    )
    for neighbor in neighbors:
        ip_address = (neighbor.get("IPAddress") or "").strip()
        if not ip_address:
            continue
        mac_address = (neighbor.get("LinkLayerAddress") or "").strip()
        compact_mac = "".join(character for character in mac_address.upper() if character in "0123456789ABCDEF")
        if compact_mac in {"000000000000", "FFFFFFFFFFFF"}:
            continue
        computers[ip_address] = {
            "ip": ip_address,
            "equipo": "",
            "mac": mac_address,
            "estado_red": neighbor.get("State") or "",
            "interfaz": neighbor.get("InterfaceAlias") or "",
            "origen": "tabla_arp_windows",
        }

    servers_output = _run_command(["cmd", "/c", "net view"], timeout=10)
    for server in parse_net_view_servers(servers_output)[:max_servers]:
        key = server.lower()
        computers.setdefault(
            key,
            {
                "ip": "",
                "equipo": server,
                "mac": "",
                "estado_red": "visible",
                "interfaz": "",
                "origen": "net_view",
            },
        )

    return sorted(
        computers.values(),
        key=lambda item: ((item.get("equipo") or "").lower(), item.get("ip") or ""),
    )


def _append_unique(value: str, addition: str) -> str:
    if not value:
        return addition
    parts = [part.strip() for part in value.split("+") if part.strip()]
    if addition not in parts:
        parts.append(addition)
    return "+".join(parts)


def _merge_mikrotik_computer(computers, key: str, payload: dict):
    current = computers.get(key, {})
    merged = {
        **current,
        **{field: value for field, value in payload.items() if value not in (None, "")},
    }
    if current.get("origen") and payload.get("origen"):
        merged["origen"] = _append_unique(current["origen"], payload["origen"])
    if current.get("estado_red") and payload.get("estado_red"):
        merged["estado_red"] = _append_unique(current["estado_red"], payload["estado_red"])
    computers[key] = merged


def merge_mikrotik_api_inventory(
    gateway_ip: str,
    prefix_length: int = 24,
    dhcp_leases=None,
    arp_entries=None,
    neighbors=None,
):
    network_info = describe_gateway_network(gateway_ip, prefix_length)
    network = ipaddress.ip_network(network_info["red"], strict=False)
    gateway_ip = network_info["gateway"]
    computers = {
        gateway_ip: {
            "ip": gateway_ip,
            "equipo": "MikroTik",
            "mac": "",
            "estado_red": "gateway_configurado",
            "interfaz": "MikroTik",
            "origen": "gateway_mikrotik",
        }
    }

    for lease in dhcp_leases or []:
        ip_address = (lease.get("active-address") or lease.get("address") or "").strip()
        if not ip_address or not _ip_in_network(ip_address, network):
            continue

        status = (lease.get("status") or "lease").strip()
        if status and status != "bound" and not lease.get("active-address"):
            continue

        mac_address = (lease.get("active-mac-address") or lease.get("mac-address") or "").strip()
        host_name = (
            lease.get("active-host-name")
            or lease.get("host-name")
            or lease.get("comment")
            or ""
        ).strip()
        _merge_mikrotik_computer(
            computers,
            ip_address,
            {
                "ip": ip_address,
                "equipo": host_name,
                "mac": mac_address,
                "estado_red": f"dhcp_{status}",
                "interfaz": lease.get("server") or "",
                "origen": "mikrotik_dhcp",
                "comentario": lease.get("comment") or "",
                "ultimo_visto": lease.get("last-seen") or "",
            },
        )

    for entry in arp_entries or []:
        ip_address = (entry.get("address") or "").strip()
        if not ip_address or not _ip_in_network(ip_address, network):
            continue
        if str(entry.get("complete") or "").lower() == "false":
            continue

        _merge_mikrotik_computer(
            computers,
            ip_address,
            {
                "ip": ip_address,
                "mac": (entry.get("mac-address") or "").strip(),
                "estado_red": "arp_activo",
                "interfaz": entry.get("interface") or "",
                "origen": "mikrotik_arp",
                "comentario": entry.get("comment") or "",
            },
        )

    for neighbor in neighbors or []:
        ip_address = (neighbor.get("address") or "").strip()
        if not ip_address or not _ip_in_network(ip_address, network):
            continue

        _merge_mikrotik_computer(
            computers,
            ip_address,
            {
                "ip": ip_address,
                "equipo": (neighbor.get("identity") or "").strip(),
                "mac": (neighbor.get("mac-address") or "").strip(),
                "estado_red": "neighbor_visible",
                "interfaz": neighbor.get("interface") or "",
                "origen": "mikrotik_neighbor",
                "plataforma": neighbor.get("platform") or "",
            },
        )

    return sorted(
        computers.values(),
        key=lambda item: (
            item.get("ip") != gateway_ip,
            ipaddress.ip_address(item["ip"]) if item.get("ip") else ipaddress.ip_address("255.255.255.255"),
            (item.get("equipo") or "").lower(),
        ),
    )


def discover_mikrotik_api_computers(
    host: str,
    username: str,
    password: str,
    port: int = 8728,
    use_ssl: bool = False,
    prefix_length: int = 24,
    timeout: int = 8,
):
    with RouterOSApiClient(
        host=host,
        username=username,
        password=password,
        port=port,
        use_ssl=use_ssl,
        timeout=timeout,
    ) as client:
        dhcp_leases = client.print_path(
            "/ip/dhcp-server/lease",
            "address,mac-address,host-name,active-address,active-mac-address,active-host-name,status,server,comment,last-seen",
        )
        arp_entries = client.print_path(
            "/ip/arp",
            "address,mac-address,interface,complete,comment,dynamic,disabled",
        )
        neighbors = client.print_path(
            "/ip/neighbor",
            "address,mac-address,identity,interface,platform,version",
        )

    return merge_mikrotik_api_inventory(
        host,
        prefix_length=prefix_length,
        dhcp_leases=dhcp_leases,
        arp_entries=arp_entries,
        neighbors=neighbors,
    )


def discover_mikrotik_lan_computers(gateway_ip: str, prefix_length: int = 24, max_hosts: int = 254):
    network_info = describe_gateway_network(gateway_ip, prefix_length, max_network_hosts=max_hosts)
    network = ipaddress.ip_network(network_info["red"], strict=False)
    gateway_ip = network_info["gateway"]

    computers = {}

    for computer in discover_active_lan_computers(max_servers=max_hosts):
        ip_address = (computer.get("ip") or "").strip()
        computer_name = (computer.get("equipo") or "").strip()
        if ip_address == gateway_ip or computer_name.lower() == "mikrotik":
            continue
        if ip_address and not _ip_in_network(ip_address, network):
            continue

        key = ip_address or computer_name.lower()
        if not key:
            continue
        computers[key] = computer

    for computer in _ping_ipv4_network(network, max_hosts=max_hosts):
        ip_address = computer["ip"]
        if ip_address == gateway_ip or (computer.get("equipo") or "").strip().lower() == "mikrotik":
            continue
        if ip_address in computers:
            computers[ip_address] = {
                **computers[ip_address],
                "estado_red": computer["estado_red"],
                "tiempo_respuesta_ms": computer.get("tiempo_respuesta_ms") or "",
            }
            if not computers[ip_address].get("equipo") and computer.get("equipo"):
                computers[ip_address]["equipo"] = computer["equipo"]
        else:
            computers[ip_address] = computer

    return sorted(
        computers.values(),
        key=lambda item: (
            ipaddress.ip_address(item["ip"]) if item.get("ip") else ipaddress.ip_address("255.255.255.255"),
            (item.get("equipo") or "").lower(),
        ),
    )


def _agent_metadata(agent):
    metadata = agent.get("metadata") or agent.get("metadata_json") or {}
    return metadata if isinstance(metadata, dict) else {}


def _as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _join_user_list(values):
    if not values:
        return ""
    if isinstance(values, str):
        return values
    return ", ".join(str(value) for value in values if value)


def _agent_session_summary(agent):
    if not agent:
        return {
            "usuarios_activos": "Sin agente",
            "usuarios_inactivos": "Sin agente",
            "usuarios_total": "Sin agente",
            "usuarios_activos_lista": "",
            "usuarios_inactivos_lista": "",
        }

    metadata = _agent_metadata(agent)
    active_count = metadata.get("usuarios_activos")
    inactive_count = metadata.get("usuarios_inactivos")
    total_count = metadata.get("usuarios_total")

    if active_count is None:
        active_count = 1 if agent.get("usuario_pc") else 0
    if inactive_count is None:
        inactive_count = 0
    if total_count is None:
        total_count = _as_int(active_count) + _as_int(inactive_count)

    return {
        "usuarios_activos": _as_int(active_count),
        "usuarios_inactivos": _as_int(inactive_count),
        "usuarios_total": _as_int(total_count),
        "usuarios_activos_lista": _join_user_list(
            metadata.get("usuarios_activos_lista") or [agent.get("usuario_pc")]
        ),
        "usuarios_inactivos_lista": _join_user_list(metadata.get("usuarios_inactivos_lista")),
    }


def _format_local_account_activity(active_count, inactive_count, last_logon):
    if isinstance(active_count, str):
        return active_count

    activity = f"{active_count} habilitadas / {inactive_count} deshabilitadas"
    if last_logon:
        activity += f" | ultimo login: {last_logon}"
    return activity


def _agent_local_account_summary(agent):
    if not agent:
        return {
            "actividad_cuenta_local": "Sin agente",
            "cuentas_locales_activas": "Sin agente",
            "cuentas_locales_inactivas": "Sin agente",
            "cuentas_locales_total": "Sin agente",
            "cuentas_locales_activas_lista": "",
            "cuentas_locales_inactivas_lista": "",
            "ultimo_inicio_sesion_local": "",
            "cuentas_locales_fuente": "",
        }

    metadata = _agent_metadata(agent)
    if "cuentas_locales_total" not in metadata:
        return {
            "actividad_cuenta_local": "No reportado por agente",
            "cuentas_locales_activas": "No reportado",
            "cuentas_locales_inactivas": "No reportado",
            "cuentas_locales_total": "No reportado",
            "cuentas_locales_activas_lista": "",
            "cuentas_locales_inactivas_lista": "",
            "ultimo_inicio_sesion_local": "",
            "cuentas_locales_fuente": "",
        }

    active_count = _as_int(metadata.get("cuentas_locales_activas"))
    inactive_count = _as_int(metadata.get("cuentas_locales_inactivas"))
    total_count = _as_int(metadata.get("cuentas_locales_total"), active_count + inactive_count)
    last_logon = metadata.get("ultimo_inicio_sesion_local") or ""

    return {
        "actividad_cuenta_local": _format_local_account_activity(active_count, inactive_count, last_logon),
        "cuentas_locales_activas": active_count,
        "cuentas_locales_inactivas": inactive_count,
        "cuentas_locales_total": total_count,
        "cuentas_locales_activas_lista": _join_user_list(metadata.get("cuentas_locales_activas_lista")),
        "cuentas_locales_inactivas_lista": _join_user_list(metadata.get("cuentas_locales_inactivas_lista")),
        "ultimo_inicio_sesion_local": last_logon,
        "cuentas_locales_fuente": metadata.get("cuentas_locales_source") or "",
    }


def _agent_work_context_summary(agent):
    if not agent:
        return {
            "actividad_actual": "Sin agente",
            "programa_activo": "",
            "ventana_activa": "",
            "programas_visibles": "",
            "programas_ingenieria": "",
            "paginas_visibles": "",
        }

    metadata = _agent_metadata(agent)
    return {
        "actividad_actual": metadata.get("actividad_actual") or "No reportado",
        "programa_activo": metadata.get("programa_activo") or "",
        "ventana_activa": metadata.get("ventana_activa") or "",
        "programas_visibles": _join_user_list(metadata.get("programas_visibles")),
        "programas_ingenieria": _join_user_list(metadata.get("programas_ingenieria")),
        "paginas_visibles": _join_user_list(metadata.get("paginas_visibles")),
        "paginas_visibles_lista": metadata.get("paginas_visibles") or [],
        "ventanas_visibles_lista": metadata.get("ventanas_visibles") or [],
        "navegadores_ventanas_lista": metadata.get("navegadores_ventanas") or [],
        "contenido_actual_lista": metadata.get("contenido_actual") or [],
    }


def merge_lan_computers_with_agents(computers, agents):
    agents_by_name = {
        (agent.get("equipo") or "").strip().lower(): agent
        for agent in agents
        if agent.get("equipo")
    }
    agents_by_ip = {}
    for agent in agents:
        for ip_address in _agent_metadata(agent).get("ip_addresses") or []:
            if ip_address:
                agents_by_ip[str(ip_address).strip()] = agent

    merged = []
    seen_agent_names = set()
    seen_agent_ips = set()

    for computer in computers:
        computer_name = (computer.get("equipo") or "").strip()
        computer_ip = (computer.get("ip") or "").strip()
        agent = agents_by_name.get(computer_name.lower()) if computer_name else None
        if not agent and computer_ip:
            agent = agents_by_ip.get(computer_ip)
        if agent:
            if computer_name:
                seen_agent_names.add(computer_name.lower())
            for ip_address in _agent_metadata(agent).get("ip_addresses") or []:
                seen_agent_ips.add(str(ip_address).strip())

        merged.append(
            {
                **computer,
                "usuario_activo": (agent or {}).get("usuario_pc") or "Sin agente",
                **_agent_session_summary(agent),
                **_agent_local_account_summary(agent),
                **_agent_work_context_summary(agent),
                "agente": "activo" if agent else "no instalado/no reporta",
                "ultimo_reporte": (agent or {}).get("last_seen_at") or "",
            }
        )

    for agent_name, agent in agents_by_name.items():
        agent_ips = {
            str(ip_address).strip()
            for ip_address in _agent_metadata(agent).get("ip_addresses") or []
            if ip_address
        }
        if agent_name in seen_agent_names or agent_ips & seen_agent_ips:
            continue
        primary_ip = sorted(agent_ips)[0] if agent_ips else ""
        merged.append(
            {
                "ip": primary_ip,
                "equipo": agent.get("equipo"),
                "mac": "",
                "estado_red": "reportado_por_agente",
                "interfaz": "",
                "origen": "agente_pc",
                "usuario_activo": agent.get("usuario_pc") or "",
                **_agent_session_summary(agent),
                **_agent_local_account_summary(agent),
                **_agent_work_context_summary(agent),
                "agente": "activo",
                "ultimo_reporte": agent.get("last_seen_at") or "",
            }
        )

    return merged


def _clean_identifier(value) -> str:
    raw_value = str(value or "").strip().lower()
    cleaned = []
    for character in raw_value:
        if character.isalnum() or character in {"-", "_", ".", ":"}:
            cleaned.append(character)
    return "".join(cleaned).strip("-_.:")


def _normalize_mac_for_key(value) -> str:
    compact = "".join(
        character
        for character in str(value or "").upper()
        if character in "0123456789ABCDEF"
    )
    if len(compact) != 12:
        return ""
    if compact in {"000000000000", "FFFFFFFFFFFF"}:
        return ""
    return "-".join(compact[index : index + 2] for index in range(0, 12, 2))


def build_managed_computer_key(computer: dict) -> str:
    mac_address = _normalize_mac_for_key((computer or {}).get("mac") or (computer or {}).get("mac-address"))
    if mac_address:
        return f"mac:{mac_address.lower()}"

    computer_name = _clean_identifier(
        (computer or {}).get("equipo")
        or (computer or {}).get("host_name")
        or (computer or {}).get("host-name")
    )
    if computer_name:
        return f"equipo:{computer_name}"

    ip_address = str((computer or {}).get("ip") or (computer or {}).get("address") or "").strip()
    if ip_address:
        return f"ip:{ip_address}"

    fingerprint = json.dumps(computer or {}, sort_keys=True, default=str)
    return f"hash:{hashlib.sha256(fingerprint.encode('utf-8')).hexdigest()[:16]}"


def _is_manageable_computer(computer: dict) -> bool:
    if not isinstance(computer, dict):
        return False
    computer_name = ((computer or {}).get("equipo") or "").strip().lower()
    origin = ((computer or {}).get("origen") or "").strip().lower()
    network_status = ((computer or {}).get("estado_red") or "").strip().lower()
    if computer_name == "mikrotik":
        return False
    if "gateway_mikrotik" in origin or network_status == "gateway_configurado":
        return False
    return True


def upsert_managed_computers(conn, computers, entregar_a_ia: bool = True):
    now = datetime.now()
    saved_keys = []

    with conn.cursor() as cur:
        for computer in computers or []:
            if not _is_manageable_computer(computer):
                continue

            computer_key = build_managed_computer_key(computer)
            equipo = str(computer.get("equipo") or "").strip()
            ip_address = str(computer.get("ip") or "").strip()
            mac_address = _normalize_mac_for_key(computer.get("mac")) or str(computer.get("mac") or "").strip()
            origin = str(computer.get("origen") or "").strip()

            cur.execute(
                """
                INSERT INTO managed_computers (
                    computer_key,
                    equipo,
                    ip,
                    mac,
                    origen,
                    rol,
                    entregar_a_ia,
                    monitorear_actividad,
                    permitir_paginas_visibles,
                    prioridad,
                    estado,
                    metadata_json,
                    updated_at,
                    last_seen_at
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    'Por clasificar',
                    %s, TRUE, TRUE, 3,
                    'administrada',
                    %s::jsonb,
                    %s,
                    %s
                )
                ON CONFLICT (computer_key)
                DO UPDATE SET
                    equipo = COALESCE(NULLIF(EXCLUDED.equipo, ''), managed_computers.equipo),
                    ip = COALESCE(NULLIF(EXCLUDED.ip, ''), managed_computers.ip),
                    mac = COALESCE(NULLIF(EXCLUDED.mac, ''), managed_computers.mac),
                    origen = COALESCE(NULLIF(EXCLUDED.origen, ''), managed_computers.origen),
                    metadata_json = EXCLUDED.metadata_json,
                    updated_at = EXCLUDED.updated_at,
                    last_seen_at = EXCLUDED.last_seen_at
                RETURNING computer_key;
                """,
                (
                    computer_key,
                    equipo,
                    ip_address,
                    mac_address,
                    origin,
                    bool(entregar_a_ia),
                    json.dumps(computer, default=str),
                    now,
                    now,
                ),
            )
            saved_keys.append(cur.fetchone()[0])

    conn.commit()
    return saved_keys


def load_managed_computers(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                computer_key,
                equipo,
                ip,
                mac,
                origen,
                rol,
                entregar_a_ia,
                monitorear_actividad,
                permitir_paginas_visibles,
                prioridad,
                notas,
                estado,
                metadata_json,
                created_at,
                updated_at,
                last_seen_at
            FROM managed_computers
            ORDER BY entregar_a_ia DESC, prioridad ASC, equipo ASC, ip ASC, computer_key ASC;
            """
        )
        rows = cur.fetchall()

    return [
        {
            "computer_key": row[0],
            "equipo": row[1],
            "ip": row[2],
            "mac": row[3],
            "origen": row[4],
            "rol": row[5],
            "entregar_a_ia": row[6],
            "monitorear_actividad": row[7],
            "permitir_paginas_visibles": row[8],
            "prioridad": row[9],
            "notas": row[10],
            "estado": row[11],
            "metadata": row[12],
            "created_at": row[13],
            "updated_at": row[14],
            "last_seen_at": row[15],
        }
        for row in rows
    ]


def load_ai_ready_computers(conn):
    return [
        computer
        for computer in load_managed_computers(conn)
        if computer.get("entregar_a_ia") and computer.get("estado") != "bloqueada"
    ]


def update_managed_computer_admin(
    conn,
    computer_key: str,
    rol: str = "Por clasificar",
    entregar_a_ia: bool = True,
    monitorear_actividad: bool = True,
    permitir_paginas_visibles: bool = True,
    prioridad: int = 3,
    notas: str = "",
    estado: str = "administrada",
):
    try:
        priority_value = int(prioridad)
    except (TypeError, ValueError):
        priority_value = 3
    priority_value = max(1, min(5, priority_value))

    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE managed_computers
            SET
                rol = %s,
                entregar_a_ia = %s,
                monitorear_actividad = %s,
                permitir_paginas_visibles = %s,
                prioridad = %s,
                notas = %s,
                estado = %s,
                updated_at = now()
            WHERE computer_key = %s
            RETURNING computer_key;
            """,
            (
                (rol or "Por clasificar").strip(),
                bool(entregar_a_ia),
                bool(monitorear_actividad),
                bool(permitir_paginas_visibles),
                priority_value,
                str(notas or "").strip(),
                (estado or "administrada").strip(),
                computer_key,
            ),
        )
        updated = cur.fetchone() is not None

    conn.commit()
    return updated


def load_monitoring_summary(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM network_sources WHERE activo = TRUE;")
        active_sources = cur.fetchone()[0]

        cur.execute("SELECT COUNT(*) FROM technical_documents WHERE estado = 'activo';")
        active_documents = cur.fetchone()[0]

        cur.execute(
            """
            SELECT COUNT(*)
            FROM agent_heartbeats
            WHERE last_seen_at >= %s;
            """,
            (datetime.now() - timedelta(minutes=10),),
        )
        live_agents = cur.fetchone()[0]

    return {
        "active_sources": active_sources,
        "active_documents": active_documents,
        "live_agents": live_agents,
    }


def load_technical_documents(conn, limit: int = 100):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT proyecto, nombre_archivo, extension, ruta, tamano_bytes, modified_at, estado
            FROM technical_documents
            ORDER BY modified_at DESC, id DESC
            LIMIT %s;
            """,
            (limit,),
        )
        rows = cur.fetchall()

    return [
        {
            "proyecto": row[0],
            "nombre_archivo": row[1],
            "extension": row[2],
            "ruta": row[3],
            "tamano_bytes": row[4],
            "modified_at": row[5],
            "estado": row[6],
        }
        for row in rows
    ]


def load_workstation_activity(conn, limit: int = 100):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT equipo, usuario_pc, accion, proyecto, ruta_archivo, extension, event_at
            FROM workstation_activity
            ORDER BY event_at DESC, id DESC
            LIMIT %s;
            """,
            (limit,),
        )
        rows = cur.fetchall()

    return [
        {
            "equipo": row[0],
            "usuario_pc": row[1],
            "accion": row[2],
            "proyecto": row[3],
            "ruta_archivo": row[4],
            "extension": row[5],
            "event_at": row[6],
        }
        for row in rows
    ]


def load_agent_heartbeats(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT equipo, usuario_pc, version_agente, rutas_vigiladas, metadata_json, last_seen_at
            FROM agent_heartbeats
            ORDER BY last_seen_at DESC, equipo ASC;
            """
        )
        rows = cur.fetchall()

    return [
        {
            "equipo": row[0],
            "usuario_pc": row[1],
            "version_agente": row[2],
            "rutas_vigiladas": row[3],
            "metadata": row[4],
            "last_seen_at": row[5],
        }
        for row in rows
    ]
