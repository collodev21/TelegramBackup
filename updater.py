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
UPDATE_RECEIPT_FILE = os.path.join(os.path.expanduser("~"), ".tgbackup_last_update.json")

_PYINSTALLER_ENV_KEYS = (
    "_MEIPASS2",
    "_PYI_ARCHIVE_FILE",
    "_PYI_APPLICATION_HOME_DIR",
    "_PYI_PARENT_PROCESS_LEVEL",
    "_PYI_SPLASH_IPC",
    "TCL_LIBRARY",
    "TK_LIBRARY",
    "PYTHONHOME",
)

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


def _clean_relaunch_env(base_env: Optional[dict] = None) -> dict:
    """Return a copy of the environment stripped of PyInstaller bootstrap variables."""
    env = dict(os.environ if base_env is None else base_env)
    for key in _PYINSTALLER_ENV_KEYS:
        env.pop(key, None)
    return env


def write_update_receipt(
    from_version: str,
    to_version: str,
    mode: str = "exe",
    sha256: str = "",
    receipt_path: str = UPDATE_RECEIPT_FILE,
) -> Optional[str]:
    """Persist a small post-update receipt so the newly launched app proves the update applied."""
    payload = {
        "from_version": str(from_version or ""),
        "to_version": str(to_version or ""),
        "mode": str(mode or "exe"),
        "sha256": str(sha256 or ""),
    }
    tmp = f"{receipt_path}.tmp.{os.getpid()}"
    try:
        parent = os.path.dirname(os.path.abspath(receipt_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, receipt_path)
        return receipt_path
    except OSError:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        return None


def consume_update_receipt(
    current_version: str,
    receipt_path: str = UPDATE_RECEIPT_FILE,
) -> Optional[dict]:
    """Read and remove the post-update receipt, verifying whether ``current_version`` matches."""
    if not receipt_path or not os.path.isfile(receipt_path):
        return None
    try:
        with open(receipt_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        data = None
    try:
        os.unlink(receipt_path)
    except OSError:
        pass
    if not isinstance(data, dict) or not data.get("to_version"):
        return None
    target_ver = str(data.get("to_version") or "")
    verified = parse_version_tuple(current_version) >= parse_version_tuple(target_ver)
    return {
        "from_version": str(data.get("from_version") or ""),
        "to_version": target_ver,
        "current_version": str(current_version or ""),
        "mode": str(data.get("mode") or "exe"),
        "sha256": str(data.get("sha256") or ""),
        "verified": bool(verified),
    }


def cleanup_old_exe_backup(current_exe: Optional[str] = None) -> bool:
    """Remove leftover ``TelegramBackup.exe.old`` backup binary after a verified launch."""
    target = current_exe or (sys.executable if getattr(sys, "frozen", False) else "")
    if not target:
        return False
    bak = os.path.abspath(target) + ".old"
    if os.path.isfile(bak):
        try:
            os.unlink(bak)
            return True
        except OSError:
            pass
    return False


def _ps_quote(value: str) -> str:
    """Safely single-quote a string literal for PowerShell."""
    return "'" + str(value).replace("'", "''") + "'"


def _prepare_relaunch_args(extra_args: Optional[list[str]] = None) -> list[str]:
    """Strip --minimized and ensure --post-update is passed to the relaunched app."""
    filtered = [a for a in (extra_args or ()) if a and a.lower() != "--minimized"]
    if "--post-update" not in [a.lower() for a in filtered]:
        filtered.append("--post-update")
    return filtered


def build_windows_exe_swap_ps1(
    current_exe: str,
    staged_exe: str,
    pid: int,
    extra_args: Optional[list[str]] = None,
    parent_pid: Optional[int] = None,
    log_path: Optional[str] = None,
) -> str:
    """Build a reliable PowerShell Windows EXE swap-and-relaunch script.

    Uses native ``Get-Process``, ``Start-Sleep``, ``Move-Item``/``Copy-Item`` retries,
    and ``Start-Process`` so it never suffers from ``timeout.exe`` console errors,
    locale-dependent ``tasklist`` output, or PyInstaller ``_MEIPASS2`` inheritance.
    """
    cur = os.path.abspath(current_exe)
    new = os.path.abspath(staged_exe)
    bak = cur + ".old"
    cur_dir = os.path.dirname(cur)
    log_file = os.path.abspath(log_path) if log_path else os.path.join(os.path.dirname(new), "update.log")
    relaunch_args = _prepare_relaunch_args(extra_args)

    pids_to_wait = [int(pid)]
    if parent_pid and int(parent_pid) > 0 and int(parent_pid) != int(pid):
        pids_to_wait.append(int(parent_pid))
    pids_literal = ", ".join(str(p) for p in pids_to_wait)
    args_literal = ", ".join(_ps_quote(a) for a in relaunch_args)
    env_keys_literal = ", ".join(_ps_quote(k) for k in _PYINSTALLER_ENV_KEYS)

    lines = [
        "$ErrorActionPreference = 'Continue'",
        f"$Target = {_ps_quote(cur)}",
        f"$TargetDir = {_ps_quote(cur_dir)}",
        f"$NewExe = {_ps_quote(new)}",
        f"$BakExe = {_ps_quote(bak)}",
        f"$LogFile = {_ps_quote(log_file)}",
        f"$PidsToWait = @({pids_literal})",
        f"$LaunchArgs = @({args_literal})",
        f"$ClearEnv = @({env_keys_literal})",
        "",
        "function Write-UpdateLog([string]$msg) {",
        "    try {",
        "        $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'",
        "        Add-Content -LiteralPath $LogFile -Value \"[$ts] $msg\" -Encoding UTF8",
        "    } catch {}",
        "}",
        "",
        "try { Set-Content -LiteralPath $LogFile -Value '' -Encoding UTF8 } catch {}",
        "Write-UpdateLog \"Starting TelegramBackup update swap (target=$Target, staged=$NewExe, pids=$($PidsToWait -join ','))\"",
        "",
        "foreach ($k in $ClearEnv) {",
        "    Remove-Item -Path \"Env:$k\" -ErrorAction SilentlyContinue",
        "}",
        "",
        "# Wait for BOTH Python child PID and PyInstaller --onefile parent bootloader PID",
        "foreach ($wpid in $PidsToWait) {",
        "    $waited = 0",
        "    while ($waited -lt 45) {",
        "        $proc = Get-Process -Id $wpid -ErrorAction SilentlyContinue",
        "        if (-not $proc) { break }",
        "        Start-Sleep -Milliseconds 1000",
        "        $waited++",
        "    }",
        "    Write-UpdateLog \"PID $wpid wait finished after ${waited}s\"",
        "}",
        "",
        "# Settle briefly for PyInstaller _MEI cleanup and Defender handle release",
        "Start-Sleep -Milliseconds 800",
        "",
        "$swapped = $false",
        "$expectedLen = 0",
        "if (Test-Path -LiteralPath $NewExe) {",
        "    $expectedLen = (Get-Item -LiteralPath $NewExe).Length",
        "}",
        "",
        "for ($attempt = 1; $attempt -le 30; $attempt++) {",
        "    try {",
        "        if (-not (Test-Path -LiteralPath $NewExe)) {",
        "            Write-UpdateLog 'Staged update binary is missing; aborting swap.'",
        "            break",
        "        }",
        "        if (Test-Path -LiteralPath $BakExe) {",
        "            Remove-Item -LiteralPath $BakExe -Force -ErrorAction SilentlyContinue",
        "        }",
        "        if (Test-Path -LiteralPath $Target) {",
        "            Move-Item -LiteralPath $Target -Destination $BakExe -Force -ErrorAction Stop",
        "        }",
        "        Copy-Item -LiteralPath $NewExe -Destination $Target -Force -ErrorAction Stop",
        "        $actualLen = (Get-Item -LiteralPath $Target -ErrorAction Stop).Length",
        "        if ($expectedLen -gt 0 -and $actualLen -ne $expectedLen) {",
        "            throw \"Size mismatch after copy (expected=$expectedLen actual=$actualLen)\"",
        "        }",
        "        Remove-Item -LiteralPath $NewExe -Force -ErrorAction SilentlyContinue",
        "        $swapped = $true",
        "        Write-UpdateLog \"Swap succeeded on attempt $attempt ($actualLen bytes).\"",
        "        break",
        "    } catch {",
        "        Write-UpdateLog \"Attempt $attempt/30 failed: $($_.Exception.Message)\"",
        "        if ((-not (Test-Path -LiteralPath $Target)) -and (Test-Path -LiteralPath $BakExe)) {",
        "            try { Move-Item -LiteralPath $BakExe -Destination $Target -Force -ErrorAction Stop } catch {}",
        "        }",
        "        Start-Sleep -Milliseconds 1000",
        "    }",
        "}",
        "",
        "if ($swapped) {",
        "    Write-UpdateLog \"Launching updated executable: $Target $($LaunchArgs -join ' ')\"",
        "} else {",
        "    Write-UpdateLog 'Swap failed after 30 attempts; relaunching previous executable.'",
        "}",
        "",
        "try {",
        "    if ($Target -match '\\.(cmd|bat)$') {",
        "        $cmdArgs = @('/c', $Target) + $LaunchArgs",
        "        Start-Process -FilePath 'cmd.exe' -ArgumentList $cmdArgs -WorkingDirectory $TargetDir -WindowStyle Hidden",
        "    } elseif ($LaunchArgs.Count -gt 0) {",
        "        Start-Process -FilePath $Target -ArgumentList $LaunchArgs -WorkingDirectory $TargetDir",
        "    } else {",
        "        Start-Process -FilePath $Target -WorkingDirectory $TargetDir",
        "    }",
        "    Write-UpdateLog 'Relaunch command dispatched successfully.'",
        "} catch {",
        "    Write-UpdateLog \"Relaunch failed: $($_.Exception.Message)\"",
        "}",
        "",
        "Start-Sleep -Milliseconds 3000",
        "if ($swapped -and (Test-Path -LiteralPath $BakExe)) {",
        "    Remove-Item -LiteralPath $BakExe -Force -ErrorAction SilentlyContinue",
        "}",
        "try { Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue } catch {}",
        "if ($swapped) { exit 0 } else { exit 1 }",
        "",
    ]
    return "\r\n".join(lines)


def build_windows_exe_swap_script(
    current_exe: str,
    staged_exe: str,
    pid: int,
    extra_args: Optional[list[str]] = None,
    parent_pid: Optional[int] = None,
    log_path: Optional[str] = None,
) -> str:
    """Build a reliable console-free Windows CMD swap script (fallback for --onefile EXEs).

    Key reliability guarantees:
    - Uses ``ping -n 2 127.0.0.1`` instead of ``timeout`` (which exits immediately with
      error when launched detached / without an interactive console).
    - Waits for BOTH the Python child ``pid`` AND the PyInstaller bootloader ``parent_pid``
      to exit before attempting the file swap.
    - Retries the backup-move and copy-replace up to 25 times (handling AV/Defender locks
      and cross-drive staging safely via ``copy /y /b``).
    - Clears PyInstaller ``_MEIPASS2`` / ``_PYI_*`` environment variables before relaunch
      so the new EXE unpacks cleanly into a fresh runtime directory.
    - Strips ``--minimized`` and appends ``--post-update`` so the newly installed app opens
      visibly and displays a verified update confirmation banner.
    """
    cur = os.path.abspath(current_exe)
    new = os.path.abspath(staged_exe)
    bak = cur + ".old"
    cur_dir = os.path.dirname(cur)
    log_file = os.path.abspath(log_path) if log_path else os.path.join(os.path.dirname(new), "update.log")
    filtered_args = _prepare_relaunch_args(extra_args)
    args_str = " ".join(f'"{a}"' for a in filtered_args)
    if cur.lower().endswith((".cmd", ".bat")):
        inner = f'"{cur}" {args_str}'.rstrip()
        launch_line = f'start "" /b /D "{cur_dir}" cmd.exe /c "{inner}"'
    else:
        launch_line = f'start "" /D "{cur_dir}" "{cur}" {args_str}'.rstrip()

    pids_to_wait = [int(pid)]
    if parent_pid and int(parent_pid) > 0 and int(parent_pid) != int(pid):
        pids_to_wait.append(int(parent_pid))

    lines = [
        "@echo off",
        "setlocal EnableDelayedExpansion",
        f'set "TARGET={cur}"',
        f'set "NEWEXE={new}"',
        f'set "BAKEXE={bak}"',
        f'set "LOG={log_file}"',
        'echo [%DATE% %TIME%] Starting TelegramBackup update swap > "%LOG%"',
    ]
    for key in _PYINSTALLER_ENV_KEYS:
        lines.append(f'set "{key}="')

    # Wait for both child Python process and PyInstaller --onefile parent bootloader to exit
    for idx, wpid in enumerate(pids_to_wait):
        lines.extend([
            f"set /a TRIES_{idx}=0",
            f":waitloop_{idx}",
            f'tasklist /FI "PID eq {wpid}" 2>NUL | find /I "{wpid}" >NUL',
            "if not errorlevel 1 (",
            f"  set /a TRIES_{idx}+=1",
            f"  if !TRIES_{idx}! GEQ 45 goto waitdone_{idx}",
            "  ping -n 2 127.0.0.1 >NUL",
            f"  goto waitloop_{idx}",
            ")",
            f":waitdone_{idx}",
        ])

    # Brief settle pause for PyInstaller _MEI cleanup & Defender handle release
    lines.extend([
        "ping -n 2 127.0.0.1 >NUL",
        "set /a SWAP_TRIES=0",
        ":swaploop",
        'if exist "%BAKEXE%" del /f /q "%BAKEXE%" >NUL 2>&1',
        'move /y "%TARGET%" "%BAKEXE%" >NUL 2>&1',
        "if errorlevel 1 (",
        "  set /a SWAP_TRIES+=1",
        '  echo [%DATE% %TIME%] Target still locked, retry !SWAP_TRIES!/25 >> "%LOG%"',
        "  if !SWAP_TRIES! GEQ 25 goto swapfail",
        "  ping -n 2 127.0.0.1 >NUL",
        "  goto swaploop",
        ")",
        'copy /y /b "%NEWEXE%" "%TARGET%" >NUL 2>&1',
        "if errorlevel 1 (",
        '  echo [%DATE% %TIME%] Copy failed, rolling back >> "%LOG%"',
        '  if exist "%BAKEXE%" move /y "%BAKEXE%" "%TARGET%" >NUL 2>&1',
        "  goto swapfail",
        ")",
        'del /f /q "%NEWEXE%" >NUL 2>&1',
        'echo [%DATE% %TIME%] Swap succeeded, launching updated EXE >> "%LOG%"',
        launch_line,
        "ping -n 4 127.0.0.1 >NUL",
        'if exist "%BAKEXE%" del /f /q "%BAKEXE%" >NUL 2>&1',
        '(goto) 2>NUL & del /f /q "%~f0" >NUL 2>&1',
        ":swapfail",
        'echo [%DATE% %TIME%] Swap failed after retries; relaunching previous EXE >> "%LOG%"',
        launch_line,
        '(goto) 2>NUL & del /f /q "%~f0" >NUL 2>&1',
        "",
    ])
    return "\r\n".join(lines)


def launch_windows_exe_swap(
    current_exe: str,
    staged_exe: str,
    pid: int,
    extra_args: Optional[list[str]] = None,
    parent_pid: Optional[int] = None,
    staging_dir: Optional[str] = None,
    prefer_powershell: bool = True,
) -> dict:
    """Write and spawn the background Windows EXE swapper without conflicting console flags.

    Never combines ``CREATE_NO_WINDOW`` and ``DETACHED_PROCESS`` (which are mutually
    exclusive on Windows ``CreateProcess``). Uses PowerShell ``apply_update.ps1`` by
    default and falls back automatically to ``apply_update.cmd`` if PowerShell is absent.
    """
    stage_root = os.path.abspath(staging_dir or os.path.dirname(os.path.abspath(staged_exe)))
    os.makedirs(stage_root, exist_ok=True)
    log_path = os.path.join(stage_root, "update.log")

    ps_exe = (shutil.which("powershell.exe") or shutil.which("powershell")) if prefer_powershell else None
    if ps_exe:
        script_path = os.path.join(stage_root, "apply_update.ps1")
        script_body = build_windows_exe_swap_ps1(
            current_exe,
            staged_exe,
            pid,
            extra_args=extra_args,
            parent_pid=parent_pid,
            log_path=log_path,
        )
        with open(script_path, "w", encoding="utf-8", newline="") as sf:
            sf.write(script_body)
        cmd = [
            ps_exe,
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            script_path,
        ]
        engine = "powershell"
    else:
        script_path = os.path.join(stage_root, "apply_update.cmd")
        script_body = build_windows_exe_swap_script(
            current_exe,
            staged_exe,
            pid,
            extra_args=extra_args,
            parent_pid=parent_pid,
            log_path=log_path,
        )
        with open(script_path, "w", encoding="utf-8", newline="") as sf:
            sf.write(script_body)
        cmd = ["cmd.exe", "/c", script_path]
        engine = "cmd"

    flags = 0
    if sys.platform == "win32":
        # Never combine CREATE_NO_WINDOW with DETACHED_PROCESS (mutually exclusive on Win32)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
        env=_clean_relaunch_env(),
    )
    return {
        "engine": engine,
        "script_path": script_path,
        "log_path": log_path,
        "pid": proc.pid,
    }


def prepare_and_launch_update(
    update_info: dict,
    app_dir: Optional[str] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    """Download, verify, and apply a GitHub update without touching user settings.

    For frozen Windows EXEs: verifies SHA-256 (when available) + PE header, writes a
    post-update receipt + detached swap script, and returns ``{"needs_exit": True, ...}``.
    For Python source installs: extracts allowed files atomically, writes a post-update
    receipt, spawns the restarted Python process, and returns ``{"needs_exit": True, ...}``.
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
    cur_ver = str(update_info.get("current_version") or "")
    new_ver = str(update_info.get("latest_version") or "")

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

        actual_sha = compute_file_sha256(staged_exe)
        checksum_url = str(update_info.get("checksum_url") or "").strip()
        if checksum_url:
            _report(0.86, "Verifying SHA-256 checksum…")
            sum_bytes = _http_get_bytes(checksum_url, timeout=15.0)
            expected = parse_sha256sums(sum_bytes.decode("utf-8", errors="replace"), "TelegramBackup.exe")
            if expected and actual_sha != expected.lower():
                try:
                    os.unlink(staged_exe)
                except OSError:
                    pass
                raise RuntimeError("SHA-256 checksum verification failed — update aborted for safety.")

        _report(0.94, "Preparing automatic EXE swap & restart…")
        write_update_receipt(cur_ver, new_ver, mode="exe", sha256=actual_sha)
        swap_meta = launch_windows_exe_swap(
            sys.executable,
            staged_exe,
            os.getpid(),
            extra_args=sys.argv[1:],
            parent_pid=os.getppid(),
            staging_dir=staging_dir,
        )
        _report(1.0, f"Swapping to {new_ver} and restarting…")
        return {
            "mode": "exe",
            "needs_exit": True,
            "version": new_ver,
            "sha256": actual_sha,
            "swap_engine": swap_meta["engine"],
            "log_path": swap_meta["log_path"],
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
    write_update_receipt(cur_ver, new_ver, mode="source")
    _report(0.95, "Relaunching updated TelegramBackup…")
    entry_script = os.path.join(target_dir, "telegram_backup_v3.py")
    relaunch_args = [a for a in sys.argv[1:] if a.lower() != "--minimized"]
    if "--post-update" not in [a.lower() for a in relaunch_args]:
        relaunch_args.append("--post-update")
    subprocess.Popen(
        [sys.executable, entry_script, *relaunch_args],
        cwd=target_dir,
        close_fds=True,
        env=_clean_relaunch_env(),
    )
    _report(1.0, "Update complete — restarting…")
    return {
        "mode": "source",
        "needs_exit": True,
        "version": new_ver,
        "updated_files": updated_files,
    }


__all__ = [
    "GITHUB_REPO",
    "RELEASES_API_URL",
    "RELEASES_PAGE_URL",
    "MAIN_VERSION_RAW_URL",
    "MAIN_ZIP_URL",
    "UPDATE_RECEIPT_FILE",
    "parse_version_tuple",
    "is_newer_version",
    "parse_sha256sums",
    "compute_file_sha256",
    "verify_file_sha256",
    "backup_user_settings",
    "write_update_receipt",
    "consume_update_receipt",
    "cleanup_old_exe_backup",
    "parse_release_payload",
    "check_for_updates",
    "download_file_with_progress",
    "is_allowed_source_relpath",
    "apply_source_zip_update",
    "build_windows_exe_swap_ps1",
    "build_windows_exe_swap_script",
    "launch_windows_exe_swap",
    "prepare_and_launch_update",
]
