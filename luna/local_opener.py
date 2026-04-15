from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path, PureWindowsPath

try:
    import winreg
except ImportError:  # pragma: no cover - only unavailable off Windows
    winreg = None


BACKEND_CONTAINER_ROOT = Path("/opt/luna")


def build_host_path_from_container(raw_path: str, host_root: str) -> Path:
    normalized = str(raw_path or "").strip()
    base_root = str(host_root or "").strip()
    if not normalized or not base_root:
        raise ValueError("Ruta de origen o raiz local no configurada")

    candidate = Path(normalized)
    if candidate.is_absolute() and not normalized.startswith(BACKEND_CONTAINER_ROOT.as_posix()):
        return Path(normalized)

    container_path = Path(normalized)
    relative = container_path.relative_to(BACKEND_CONTAINER_ROOT)
    return Path(PureWindowsPath(base_root).joinpath(*relative.parts))


def resolve_local_open_path(raw_path: str, host_root: str) -> Path:
    normalized = str(raw_path or "").strip()
    if not normalized:
        raise ValueError("Ruta no proporcionada")

    if normalized.startswith(BACKEND_CONTAINER_ROOT.as_posix()):
        candidate = build_host_path_from_container(normalized, host_root)
    else:
        candidate = Path(normalized)

    resolved = candidate.expanduser().resolve()
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(f"Archivo no disponible: {resolved}")
    return resolved


def ensure_allowed_path(path: Path, host_root: str) -> Path:
    allowed_root = Path(str(host_root or "").strip()).expanduser().resolve()
    resolved = path.expanduser().resolve()
    if allowed_root == resolved or allowed_root in resolved.parents:
        return resolved
    raise PermissionError(f"Ruta fuera de la raiz permitida: {resolved}")


def find_winword_executable() -> str:
    direct = shutil.which("WINWORD.EXE") or shutil.which("winword.exe")
    if direct:
        return direct

    if winreg is None:
        return ""

    registry_locations = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\WINWORD.EXE"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\WINWORD.EXE"),
    ]
    for hive, subkey in registry_locations:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _ = winreg.QueryValueEx(key, "")
                if value:
                    return str(value)
        except OSError:
            continue
    return ""


def launch_local_file(path: Path, app: str = "default") -> str:
    resolved = path.expanduser().resolve()
    app_key = str(app or "default").strip().lower()

    if app_key == "word":
        winword = find_winword_executable()
        if winword:
            subprocess.Popen([winword, str(resolved)], close_fds=True)
            return "word"

    os.startfile(str(resolved))  # type: ignore[attr-defined]
    return "default"
