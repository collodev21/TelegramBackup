"""Safe, dependency-free GitHub in-app auto-updater for TelegramBackup.

Checks GitHub Releases (with raw-branch fallback when no release tag exists yet),
downloads updates off the UI thread with progress reporting, verifies SHA-256
checksums for Windows EXE releases, backs up user settings before applying, and
never touches any ``.tgbackup_v3_*`` or ``.tgbackup_v4_*`` user data files.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional

GITHUB_REPO = "collodev21/TelegramBackup"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
MAIN_VERSION_RAW_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/telegram_backup_v3.py"
MAIN_ZIP_URL = f"https://github.com/{GITHUB_REPO}/archive/refs/heads/main.zip"

ALLOWED_SOURCE_FILES = {
    "telegram_backup_v3.py",
    "drive_backup.py",
    "bandwidth.py",
    "updater.py",
    "setup.py",
    "requirements.txt",
    "Launch_TelegramBackup.bat",
    "README.md",
    "LICENSE",
    "SECURITY.md",
}
ALLOWED_SOURCE_PREFIXES = ("assets/", "docs/", "tests/")


def parse_version_tuple(version_str: str | None) -> tuple[int, ...]:
    """Parse a version tag like 'v5.16', '5.16.0', or 'v5.15-rc1' into an int tuple."""
    text = str(version_str or "").strip()
    m = re.search(r"(\d+(?:\.\d+)*)", text)
    if not m:
        return (0,)
    parts = [int(p) for p in m.group(1).split(".") if p.isdigit()]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts) if parts else (0,)


def is_newer_version(latest: str | None, current: str | None) -> bool:
    """Return True strictly when ``latest`` is semantically newer than ``current``."""
    lat = parse_version_tuple(latest)
    cur = parse_version_tuple(current)
    max_len = max(len(lat), len(cur))
    lat_pad = lat + (0,) * (max_len - len(lat))
    cur_pad = cur + (0,) * (max_len - len(cur))
    return lat_pad > cur_pad


def parse_sha256sums(text: str | None, filename: str = "TelegramBackup.exe") -> Optional[str]:
    """Extract the expected lowercase SHA-256 hex digest for ``filename``."""
    target = filename.strip().lower()
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line)
        if not m:
            continue
        digest, name = m.group(1).lower(), os.path.basename(m.group(2).strip()).lower()
        if name == target:
            return digest
    return None


def compute_file_sha256(path: str) -> str:
    """Stream-compute SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_file_sha256(path: str, expected_hex: str | None) -> bool:
    """Verify ``path`` against ``expected_hex`` (case-insensitive)."""
    if not expected_hex or not os.path.isfile(path):
        return False
    return compute_file_sha256(path) == str(expected_hex).strip().lower()


def backup_user_settings(home_dir: str | None = None) -> Optional[str]:
    """Create a safety snapshot of ``.tgbackup_v3_config.json`` before applying an update."""
    root = home_dir or os.path.expanduser("~")
    src = os.path.join(root, ".tgbackup_v3_config.json")
    if not os.path.isfile(src):
        return None
    dst = os.path.join(root, ".tgbackup_v3_config.json.pre_update.bak")
    tmp = f"{dst}.tmp.{os.getpid()}"
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        return dst
    except OSError:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        return None


def _http_get_bytes(url: str, timeout: float = 12.0, user_agent: str = "TelegramBackup-Updater") -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "application/vnd.github+json, application/octet-stream, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_release_payload(payload: dict, current_version: str, is_frozen: Optional[bool] = None) -> dict:
    """Parse a GitHub Releases API JSON response into a normalized update descriptor."""
    tag = str(payload.get("tag_name") or payload.get("name") or "").strip()
    html_url = str(payload.get("html_url") or RELEASES_PAGE_URL).strip()
    notes = str(payload.get("body") or "").strip()
    zipball = str(payload.get("zipball_url") or MAIN_ZIP_URL).strip()

    exe_url = ""
    exe_size = 0
    checksum_url = ""
    for asset in (payload.get("assets") or ()):
        if not isinstance(asset, dict):
            continue
        aname = str(asset.get("name") or "").strip().lower()
        dl_url = str(asset.get("browser_download_url") or "").strip()
        if not dl_url:
            continue
        if aname == "telegrambackup.exe" or (not exe_url and aname.endswith(".exe")):
            exe_url = dl_url
            exe_size = int(asset.get("size") or 0)
        elif aname in {"sha256sums.txt", "checksums.txt"} or "sha256" in aname:
            checksum_url = dl_url

    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
    return {
        "ok": bool(tag),
        "current_version": str(current_version),
        "latest_version": tag,
        "update_available": bool(tag and is_newer_version(tag, current_version)),
        "release_url": html_url,
        "release_notes": notes,
        "exe_url": exe_url,
        "exe_size": exe_size,
        "checksum_url": checksum_url,
        "source_zip_url": zipball,
        "is_frozen": frozen,
        "source": "github_release",
        "error": "" if tag else "Release tag missing in GitHub API response.",
    }


def check_for_updates(
    current_version: str,
    repo: str = GITHUB_REPO,
    timeout: float = 10.0,
    is_frozen: Optional[bool] = None,
) -> dict:
    """Query GitHub for the latest release (with main-branch fallback if no release exists)."""
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    ua = f"TelegramBackup/{current_version}"
    try:
        raw = _http_get_bytes(api_url, timeout=timeout, user_agent=ua)
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(payload, dict) and payload.get("tag_name"):
            return parse_release_payload(payload, current_version, is_frozen=frozen)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            return {
                "ok": False,
                "current_version": str(current_version),
                "latest_version": "",
                "update_available": False,
                "release_url": f"https://github.com/{repo}/releases",
                "release_notes": "",
                "exe_url": "",
                "exe_size": 0,
                "checksum_url": "",
                "source_zip_url": f"https://github.com/{repo}/archive/refs/heads/main.zip",
                "is_frozen": frozen,
                "source": "error",
                "error": f"GitHub API HTTP {exc.code}: {exc.reason}",
            }
    except Exception as exc:
        return {
            "ok": False,
            "current_version": str(current_version),
            "latest_version": "",
            "update_available": False,
            "release_url": f"https://github.com/{repo}/releases",
            "release_notes": "",
            "exe_url": "",
            "exe_size": 0,
            "checksum_url": "",
            "source_zip_url": f"https://github.com/{repo}/archive/refs/heads/main.zip",
            "is_frozen": frozen,
            "source": "error",
            "error": str(exc),
        }

    # Fallback when no GitHub Release exists yet: inspect VERSION on main branch
    raw_url = f"https://raw.githubusercontent.com/{repo}/main/telegram_backup_v3.py"
    try:
        src_head = _http_get_bytes(raw_url, timeout=timeout, user_agent=ua).decode("utf-8", errors="replace")[:8192]
        m = re.search(r'VERSION\s*=\s*["\'](v?\d+(?:\.\d+)*)["\']', src_head)
        latest = m.group(1) if m else ""
        return {
            "ok": bool(latest),
            "current_version": str(current_version),
            "latest_version": latest,
            "update_available": bool(latest and is_newer_version(latest, current_version)),
            "release_url": f"https://github.com/{repo}/commits/main",
            "release_notes": "Latest build from main branch on GitHub.",
            "exe_url": "",
            "exe_size": 0,
            "checksum_url": "",
            "source_zip_url": f"https://github.com/{repo}/archive/refs/heads/main.zip",
            "is_frozen": frozen,
            "source": "github_main",
            "error": "" if latest else "Could not parse remote VERSION.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "current_version": str(current_version),
            "latest_version": "",
            "update_available": False,
            "release_url": f"https://github.com/{repo}/releases",
            "release_notes": "",
            "exe_url": "",
            "exe_size": 0,
            "checksum_url": "",
            "source_zip_url": f"https://github.com/{repo}/archive/refs/heads/main.zip",
            "is_frozen": frozen,
            "source": "error",
            "error": str(exc),
        }


def download_file_with_progress(
    url: str,
    dest_path: str,
    progress_cb: Optional[Callable[[float, int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: float = 30.0,
    expected_size: int = 0,
) -> int:
    """Download ``url`` atomically to ``dest_path`` with optional progress & cancellation."""
    parent = os.path.dirname(os.path.abspath(dest_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{dest_path}.part.{os.getpid()}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "TelegramBackup-Updater",
            "Accept": "application/octet-stream, */*",
        },
    )
    downloaded = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            hdr_len = resp.headers.get("Content-Length")
            total = int(hdr_len) if (hdr_len and str(hdr_len).isdigit()) else int(expected_size or 0)
            with open(tmp_path, "wb") as out:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise RuntimeError("Update download cancelled")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb:
                        frac = min(1.0, downloaded / total) if total > 0 else 0.0
                        progress_cb(frac, downloaded, total)
        os.replace(tmp_path, dest_path)
        if progress_cb:
            progress_cb(1.0, downloaded, downloaded)
        return downloaded
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def is_allowed_source_relpath(rel_path: str) -> bool:
    """Return True if ``rel_path`` inside a GitHub archive is safe to update."""
    norm = str(rel_path or "").replace("\\", "/").lstrip("/")
    if not norm or norm.endswith("/"):
        return False
    parts = norm.split("/")
    if any(p in {"", ".", ".."} for p in parts):
        return False
    if norm in ALLOWED_SOURCE_FILES:
        return True
    return any(norm.startswith(pref) for pref in ALLOWED_SOURCE_PREFIXES)


def apply_source_zip_update(zip_path: str, app_dir: str) -> list[str]:
    """Safely extract allowed app source files from ``zip_path`` into ``app_dir``.

    Never modifies user config/history/token files or ``.git/``.
    """
    target_root = os.path.abspath(app_dir)
    if not os.path.isdir(target_root):
        raise FileNotFoundError(f"Application directory not found: {app_dir}")
    updated: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename.replace("\\", "/")
            # Strip GitHub archive top-level folder prefix (e.g. TelegramBackup-main/)
            if "/" not in raw_name:
                continue
            rel = raw_name.split("/", 1)[1]
            if not is_allowed_source_relpath(rel):
                continue
            dest = os.path.abspath(os.path.join(target_root, *rel.split("/")))
            if not (dest == target_root or dest.startswith(target_root + os.sep)):
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = f"{dest}.upd.{os.getpid()}"
            try:
                with zf.open(info, "r") as src_h, open(tmp, "wb") as dst_h:
                    shutil.copyfileobj(src_h, dst_h)
                os.replace(tmp, dest)
                updated.append(rel)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
    if "telegram_backup_v3.py" not in updated:
        raise RuntimeError("Update archive did not contain telegram_backup_v3.py.")
    return sorted(updated)


def build_windows_exe_swap_script(
    current_exe: str,
    staged_exe: str,
    pid: int,
    extra_args: Optional[list[str]] = None,
) -> str:
    """Build a safe Windows CMD helper script that swaps the EXE after exit and relaunches."""
    cur = os.path.abspath(current_exe)
    new = os.path.abspath(staged_exe)
    bak = cur + ".old"
    args_str = " ".join(f'"{a}"' for a in (extra_args or ()) if a)
    launch_line = f'start "" "{cur}" {args_str}'.rstrip()
    return "\r\n".join([
        "@echo off",
        "setlocal",
        f'set "TARGET={cur}"',
        f'set "NEWEXE={new}"',
        f'set "BAKEXE={bak}"',
        "set /a TRIES=0",
        ":waitloop",
        f'tasklist /FI "PID eq {int(pid)}" 2>NUL | find /I "{int(pid)}" >NUL',
        "if not errorlevel 1 (",
        "  set /a TRIES+=1",
        "  if %TRIES% GEQ 30 goto swap",
        "  timeout /t 1 /nobreak >NUL",
        "  goto waitloop",
        ")",
        ":swap",
        'if exist "%BAKEXE%" del /f /q "%BAKEXE%" >NUL 2>&1',
        'move /y "%TARGET%" "%BAKEXE%" >NUL 2>&1',
        'move /y "%NEWEXE%" "%TARGET%" >NUL 2>&1',
        "if errorlevel 1 (",
        '  if exist "%BAKEXE%" move /y "%BAKEXE%" "%TARGET%" >NUL 2>&1',
        "  exit /b 1",
        ")",
        launch_line,
        'timeout /t 2 /nobreak >NUL',
        'if exist "%BAKEXE%" del /f /q "%BAKEXE%" >NUL 2>&1',
        'del /f /q "%~f0" >NUL 2>&1',
        "",
    ])


def prepare_and_launch_update(
    update_info: dict,
    app_dir: Optional[str] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    """Download, verify, and apply a GitHub update without touching user settings.

    For frozen Windows EXEs: verifies SHA-256 (when available) + PE header, writes a
    post-exit swap script, spawns it detached, and returns ``{"needs_exit": True, ...}``.
    For Python source installs: extracts allowed files atomically and spawns the
    restarted Python process, returning ``{"needs_exit": True, ...}``.
    """
    def _report(frac: float, msg: str):
        if progress_cb:
            try:
                progress_cb(max(0.0, min(1.0, float(frac))), msg)
            except Exception:
                pass

    backup_user_settings()
    staging_dir = os.path.join(tempfile.gettempdir(), "TelegramBackup_Update")
    os.makedirs(staging_dir, exist_ok=True)

    is_frozen = bool(update_info.get("is_frozen", getattr(sys, "frozen", False)))
    if is_frozen:
        exe_url = str(update_info.get("exe_url") or "").strip()
        if not exe_url:
            raise RuntimeError(
                "No Windows EXE asset was found on this GitHub release yet. "
                "Open the Releases page to download manually."
            )
        staged_exe = os.path.join(staging_dir, "TelegramBackup_new.exe")
        _report(0.05, "Downloading TelegramBackup.exe…")
        download_file_with_progress(
            exe_url,
            staged_exe,
            progress_cb=lambda f, dl, tot: _report(
                0.05 + f * 0.78,
                f"Downloading TelegramBackup.exe ({dl / (1024 * 1024):.1f} MB"
                + (f" / {tot / (1024 * 1024):.1f} MB)" if tot > 0 else ")"),
            ),
            cancel_event=cancel_event,
            expected_size=int(update_info.get("exe_size") or 0),
        )
        # Validate PE header
        with open(staged_exe, "rb") as fh:
            magic = fh.read(2)
        if magic != b"MZ" or os.path.getsize(staged_exe) < 1024 * 1024:
            try:
                os.unlink(staged_exe)
            except OSError:
                pass
            raise RuntimeError("Downloaded executable failed integrity check (invalid PE binary).")

        checksum_url = str(update_info.get("checksum_url") or "").strip()
        if checksum_url:
            _report(0.86, "Verifying SHA-256 checksum…")
            sum_bytes = _http_get_bytes(checksum_url, timeout=15.0)
            expected = parse_sha256sums(sum_bytes.decode("utf-8", errors="replace"), "TelegramBackup.exe")
            if expected and not verify_file_sha256(staged_exe, expected):
                try:
                    os.unlink(staged_exe)
                except OSError:
                    pass
                raise RuntimeError("SHA-256 checksum verification failed — update aborted for safety.")

        _report(0.94, "Preparing automatic EXE swap & restart…")
        script_path = os.path.join(staging_dir, "apply_update.cmd")
        script_body = build_windows_exe_swap_script(
            sys.executable,
            staged_exe,
            os.getpid(),
            extra_args=sys.argv[1:],
        )
        with open(script_path, "w", encoding="utf-8", newline="") as sf:
            sf.write(script_body)

        flags = 0
        if sys.platform == "win32":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(["cmd.exe", "/c", script_path], creationflags=flags, close_fds=True)
        _report(1.0, "Restarting into updated TelegramBackup…")
        return {
            "mode": "exe",
            "needs_exit": True,
            "version": update_info.get("latest_version", ""),
            "updated_files": ["TelegramBackup.exe"],
        }

    # Source installation mode
    target_dir = os.path.abspath(app_dir or os.path.dirname(os.path.abspath(__file__)))
    zip_url = str(update_info.get("source_zip_url") or MAIN_ZIP_URL).strip()
    staged_zip = os.path.join(staging_dir, "TelegramBackup_src.zip")
    _report(0.08, "Downloading latest GitHub source archive…")
    download_file_with_progress(
        zip_url,
        staged_zip,
        progress_cb=lambda f, dl, tot: _report(
            0.08 + f * 0.68,
            f"Downloading source ({dl / 1024:.0f} KB" + (f" / {tot / 1024:.0f} KB)" if tot > 0 else ")"),
        ),
        cancel_event=cancel_event,
    )
    _report(0.82, "Applying source update (settings untouched)…")
    updated_files = apply_source_zip_update(staged_zip, target_dir)
    try:
        os.unlink(staged_zip)
    except OSError:
        pass
    _report(0.95, "Relaunching updated TelegramBackup…")
    entry_script = os.path.join(target_dir, "telegram_backup_v3.py")
    subprocess.Popen([sys.executable, entry_script, *sys.argv[1:]], cwd=target_dir, close_fds=True)
    _report(1.0, "Update complete — restarting…")
    return {
        "mode": "source",
        "needs_exit": True,
        "version": update_info.get("latest_version", ""),
        "updated_files": updated_files,
    }


__all__ = [
    "GITHUB_REPO",
    "RELEASES_API_URL",
    "RELEASES_PAGE_URL",
    "MAIN_VERSION_RAW_URL",
    "MAIN_ZIP_URL",
    "parse_version_tuple",
    "is_newer_version",
    "parse_sha256sums",
    "compute_file_sha256",
    "verify_file_sha256",
    "backup_user_settings",
    "parse_release_payload",
    "check_for_updates",
    "download_file_with_progress",
    "is_allowed_source_relpath",
    "apply_source_zip_update",
    "build_windows_exe_swap_script",
    "prepare_and_launch_update",
]
