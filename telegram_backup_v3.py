"""
TelegramBackup v5.20
====================
Auto-backup any folder on your Windows PC to Telegram, Google Drive, or both.
New files are detected and uploaded automatically without hogging CPU, disk, or RAM.

Author  : 3ala
Version : 5.20
License : MIT
GitHub  : https://github.com/collodev21/TelegramBackup

v5.20 Highlights:
  - Rolling Config Snapshots & Portable Vault Recovery Bundle (.zip):
    Automatically rotates up to 5 timestamped config snapshots (.bak1-.bak5) on
    every settings change with one-click Restore Snapshot modal, plus an off-thread
    Portable Vault Bundle (.zip) exporter with explicit secret redaction control.
  - Staging & OS Drive Low-Disk-Space Guard (min_free_disk_mb):
    Monitors free disk space before writing temporary zip archives or large-file
    split chunks, surfaces low-disk warnings in Health Diagnostics & Dashboard Hero,
    and shows live free disk telemetry in Settings.
  - Searchable, Filterable & Sortable Backup Sources Toolbar:
    Instantly filter watched folders (All / Active / Paused / Pending / Missing),
    search by path, and sort by Pending First, Most Files, or A-Z across both Dark
    and Light themes without rescanning disk.
  - 100% backward compatible with existing .tgbackup_v3_* config & history files.
"""

from __future__ import annotations

import asyncio
import csv
import ctypes
import fnmatch
import gc
import hashlib
import heapq
import html
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
import zipfile
import tkinter as tk
from collections import deque
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from bandwidth import BandwidthLimiter, PriorityPathQueue, ThrottledReader, normalize_priority_mode
from updater import (
    GITHUB_REPO,
    RELEASES_PAGE_URL,
    check_for_updates,
    cleanup_old_exe_backup,
    consume_update_receipt,
    is_newer_version,
    prepare_and_launch_update,
)
from telegram import Bot, InputFile
from telegram.error import TelegramError
from telegram.request import HTTPXRequest
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

try:
    from drive_backup import (
        DriveUploader,
        GoogleDriveClient,
        drive_available,
        drive_install_hint,
    )
    DRIVE_MODULE_OK = True
except ImportError:
    DRIVE_MODULE_OK = False
    GoogleDriveClient = DriveUploader = None

    def drive_available():
        return False

    def drive_install_hint():
        return "Google Drive support is not installed."

TRAY_OK = False
try:
    import pystray
    from PIL import Image, ImageDraw
    TRAY_OK = True
except ImportError:
    Image = ImageDraw = pystray = None

WIN_OK = False
try:
    import winreg
    WIN_OK = True
except ImportError:
    winreg = None

# ── Paths & constants (100% backward compatible with v3/v4) ───────────────────
CONFIG_FILE  = os.path.join(os.path.expanduser("~"), ".tgbackup_v3_config.json")
HISTORY_FILE = os.path.join(os.path.expanduser("~"), ".tgbackup_v3_history.json")
STATS_FILE   = os.path.join(os.path.expanduser("~"), ".tgbackup_v4_stats.json")
MAX_SIZE     = 50 * 1024 * 1024
APP_NAME     = "TelegramBackup"
REG_KEY      = r"Software\Microsoft\Windows\CurrentVersion\Run"
VERSION      = "v5.20"
AUTHOR       = "Made by 3ala"

CAPTION_PRESETS = {
    "Standard": "",
    "Compact": "📦 <b>{filename}</b> ({size}) • <code>{machine_id}</code>",
    "Detailed": (
        "📦 <b>TelegramBackup {version}</b>\n"
        "<code>{filename}</code>\n"
        "📁 {folder}\n"
        "📂 {category}  •  💾 {size}\n"
        "📅 {date} {time}  •  🖥️ <code>{machine_id}</code>"
    ),
    "Minimal": "<code>{filename}</code> — {size}",
}
CAPTION_PLACEHOLDERS = [
    "{filename}", "{size}", "{folder}", "{category}",
    "{date}", "{time}", "{machine_id}", "{version}",
]

IGNORE_PRESETS = {
    "Dev Artifacts": ["node_modules/*", ".git/*", "__pycache__/*", ".venv/*", "*.pyc"],
    "Logs & Temp": ["*.log", "*.bak", "*.old", "*.swp", "*.dmp"],
    "System Cache": ["$RECYCLE.BIN/*", "System Volume Information/*", "*.cache"],
}
FOLDER_RULE_PRESETS = {
    **IGNORE_PRESETS,
    "Installers": ["*.exe", "*.msi", "*.iso", "*.dmg"],
}
MAX_AGE_PRESETS = [0, 1, 7, 30, 90, 365]

QUICK_SPEED_PRESETS = ["Unlimited", "512 KB/s", "1 MB/s", "2 MB/s", "5 MB/s"]
DAILY_QUOTA_PRESETS = [0, 250, 500, 1024, 2048, 5120, 10240]
DAILY_QUOTA_CHOICES = ["Off", "250 MB", "500 MB", "1 GB", "2 GB", "5 GB", "10 GB"]
SPLIT_CHUNK_PRESETS = [20, 35, 45, 49]
SPLIT_CHUNK_CHOICES = ["20 MB", "35 MB", "45 MB", "49 MB"]
SNOOZE_PRESETS = [15, 30, 60, 120]
SNOOZE_CHOICES = [("15 min", 15), ("30 min", 30), ("1 hour", 60), ("2 hours", 120)]
FOLDER_DEST_MODES = ("both", "telegram", "drive")
FOLDER_DEST_LABELS = {
    "both": "TG + Drive",
    "telegram": "Telegram Only",
    "drive": "Drive Only",
}

DEFAULT_SMART_IGNORE_PATTERNS = [
    "~$*",
    "*.tmp",
    "*.temp",
    "*.part",
    "*.partial",
    "*.crdownload",
    "*.download",
    "Thumbs.db",
    "desktop.ini",
    ".DS_Store",
]

THEMES = {
    "dark": {
        "bg": "#0b0f17",
        "sidebar": "#0f1520",
        "card": "#141c2b",
        "card2": "#1a2436",
        "border": "#233046",
        "accent": "#10b981",
        "accent_hover": "#34d399",
        "accent2": "#3b82f6",
        "accent2_hover": "#60a5fa",
        "purple": "#a78bfa",
        "warn": "#f59e0b",
        "err": "#ef4444",
        "text": "#f1f5f9",
        "sub": "#8b9cb6",
        "done": "#34d399",
        "inp": "#0d131f",
        "tag": "#1e293b",
        "hover": "#25334a",
        "active_nav": "#152b2b",
        "graph_bg": "#0c121d",
        "graph_ln": "#10b981",
        "graph_fi": "#0f352c",
        "prog_bg": "#1e293b",
        "btn_fg_dark": "#041510",
        "odd_row": "#111827",
    },
    "light": {
        "bg": "#f4f6fa",
        "sidebar": "#edf1f7",
        "card": "#ffffff",
        "card2": "#f8fafc",
        "border": "#dce3ed",
        "accent": "#059669",
        "accent_hover": "#047857",
        "accent2": "#2563eb",
        "accent2_hover": "#1d4ed8",
        "purple": "#7c3aed",
        "warn": "#d97706",
        "err": "#dc2626",
        "text": "#0f172a",
        "sub": "#64748b",
        "done": "#059669",
        "inp": "#f8fafc",
        "tag": "#e8eef5",
        "hover": "#dde7f3",
        "active_nav": "#d1fae5",
        "graph_bg": "#f8fafc",
        "graph_ln": "#059669",
        "graph_fi": "#d1fae5",
        "prog_bg": "#e2e8f0",
        "btn_fg_dark": "#ffffff",
        "odd_row": "#f1f5f9",
    },
}

FILE_CATS = {
    "📄 Documents":   [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".rtf", ".odt", ".csv"],
    "🖼️ Images":      [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".tiff", ".ico", ".heic", ".raw"],
    "🎬 Videos":      [".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".3gp", ".mpeg"],
    "🎵 Audio":       [".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".opus"],
    "🗜️ Archives":    [".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"],
    "💻 Code":        [".py", ".js", ".ts", ".html", ".css", ".java", ".cpp", ".c", ".cs", ".php", ".go", ".rs", ".sh", ".json", ".xml", ".sql"],
    "🗃️ Databases":   [".db", ".sqlite", ".sqlite3", ".mdb", ".bak"],
    "📦 Executables": [".exe", ".msi", ".apk", ".dmg", ".deb"],
}

WIZARD_STEPS = [
    (1, "Create Bot", "🤖"),
    (2, "Add to Group", "👥"),
    (3, "Bot Token", "🔑"),
    (4, "Chat ID", "💬"),
    (5, "Watch Folders", "📁"),
    (6, "File Types", "🗂️"),
    (7, "Destinations", "☁️"),
    (8, "Launch", "🚀"),
]

# ── DPI, resources & atomic persistence helpers ───────────────────────────────


def enable_high_dpi():
    """Enable per-monitor DPI awareness on Windows before creating Tk root."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def apply_windows_titlebar_theme(window, dark: bool = True):
    """Sync Windows 10/11 native title bar dark/light chrome via DwmSetWindowAttribute."""
    if sys.platform != "win32" or window is None:
        return
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()
        val = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_int(attr),
                ctypes.byref(val),
                ctypes.sizeof(val),
            )
            if res == 0:
                break
    except Exception:
        pass


def apply_windows_eco_mode(enable: bool = True) -> bool:
    """Apply or clear Windows Below-Normal priority and EcoQoS power throttling."""
    if sys.platform != "win32":
        return False
    applied = False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        h_proc = kernel32.GetCurrentProcess()
        prio = 0x00004000 if enable else 0x00000020  # BELOW_NORMAL vs NORMAL
        kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetPriorityClass.restype = ctypes.c_int
        if kernel32.SetPriorityClass(h_proc, prio):
            applied = True

        class _POWER_THROTTLING(ctypes.Structure):
            _fields_ = [
                ("Version", ctypes.c_uint32),
                ("ControlMask", ctypes.c_uint32),
                ("StateMask", ctypes.c_uint32),
            ]

        state = _POWER_THROTTLING(
            Version=1,
            ControlMask=0x1,  # PROCESS_POWER_THROTTLING_EXECUTION_SPEED
            StateMask=0x1 if enable else 0x0,
        )
        kernel32.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetProcessInformation.restype = ctypes.c_int
        # ProcessPowerThrottling == 4
        if kernel32.SetProcessInformation(h_proc, 4, ctypes.byref(state), ctypes.sizeof(state)):
            applied = True
    except Exception:
        pass
    return applied


def trim_process_memory(collect_gc: bool = True) -> bool:
    """Run garbage collection and ask Windows to trim unused working-set pages."""
    if collect_gc:
        try:
            gc.collect()
        except Exception:
            pass
    if sys.platform != "win32":
        return bool(collect_gc)
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetProcessWorkingSetSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
        kernel32.SetProcessWorkingSetSize.restype = ctypes.c_int
        h_proc = kernel32.GetCurrentProcess()
        return bool(kernel32.SetProcessWorkingSetSize(h_proc, ctypes.c_size_t(-1), ctypes.c_size_t(-1)))
    except Exception:
        return False


def get_process_memory_mb() -> float:
    """Return current resident working-set memory in MB (0.0 on unsupported platforms)."""
    if sys.platform != "win32":
        return 0.0
    try:
        class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_uint32),
                ("PageFaultCount", ctypes.c_uint32),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        h_proc = kernel32.GetCurrentProcess()
        fn = getattr(kernel32, "K32GetProcessMemoryInfo", None)
        if fn is None:
            fn = ctypes.windll.psapi.GetProcessMemoryInfo
        fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS), ctypes.c_uint32]
        fn.restype = ctypes.c_int
        if fn(h_proc, ctypes.byref(counters), counters.cb):
            return round(counters.WorkingSetSize / (1024 * 1024), 1)
    except Exception:
        pass
    return 0.0


def cleanup_stale_history_tmps(dir_path: str | None = None, max_age_hours: float = 24.0) -> int:
    """Remove leftover orphaned ``.tgbackup_v*.json.tmp.*`` files older than ``max_age_hours``."""
    target = dir_path or os.path.expanduser("~")
    if not target or not os.path.isdir(target):
        return 0
    cutoff = time.time() - max(0.0, float(max_age_hours)) * 3600.0
    removed = 0
    try:
        with os.scandir(target) as it:
            for entry in it:
                name = entry.name
                if not name.startswith(".tgbackup_v") or ".json.tmp." not in name:
                    continue
                try:
                    if entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_mtime <= cutoff:
                        os.unlink(entry.path)
                        removed += 1
                except OSError:
                    continue
    except OSError:
        pass
    return removed


def resource_path(relative_path: str) -> str:
    """Resolve bundled asset path for both source runs and PyInstaller one-file EXE."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    candidate = os.path.join(base, relative_path)
    if os.path.exists(candidate):
        return candidate
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)


def atomic_write_json(path: str, payload, indent=None):
    """Atomically write JSON via same-directory temp file + fsync + os.replace."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            if indent is None:
                json.dump(payload, handle, separators=(",", ":"))
            else:
                json.dump(payload, handle, indent=indent)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def get_machine_id():
    return hashlib.md5(str(uuid.getnode()).encode()).hexdigest()[:12].upper()


def load_cfg(path=CONFIG_FILE):
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {}


def save_cfg(d, path=CONFIG_FILE):
    atomic_write_json(path, d, indent=2)


def load_hist(path=HISTORY_FILE):
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return set(json.load(f))
    except Exception:
        pass
    return set()


def save_hist(s, path=HISTORY_FILE):
    atomic_write_json(path, list(s))


class HistoryStore:
    """Thread-safe debounced atomic JSON store for uploaded file keys."""

    def __init__(self, path: str = HISTORY_FILE, debounce_seconds: float = 45.0):
        self.path = path
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self._lock = threading.Lock()
        self._items = load_hist(path)
        self._dirty = False
        self._last_flush = time.monotonic()

    def __contains__(self, key) -> bool:
        with self._lock:
            return key in self._items

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def add(self, key: str) -> None:
        with self._lock:
            if key not in self._items:
                self._items.add(key)
                self._dirty = True
        self.flush(force=False)

    def remove_keys(self, keys: set[str]) -> int:
        if not keys:
            return 0
        with self._lock:
            removed = len(self._items.intersection(keys))
            if removed:
                self._items.difference_update(keys)
                self._dirty = True
        if removed:
            self.flush(force=True)
        return removed

    def flush(self, force: bool = False) -> bool:
        with self._lock:
            if not self._dirty:
                return False
            now = time.monotonic()
            if not force and (now - self._last_flush) < self.debounce_seconds:
                return False
            snapshot = list(self._items)
            self._dirty = False
            self._last_flush = now
        try:
            atomic_write_json(self.path, snapshot)
            return True
        except OSError:
            with self._lock:
                self._dirty = True
            return False


def fhash(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(128 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def get_exe_path():
    return sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)


def set_autostart(on, minimized=False):
    if not WIN_OK:
        return
    try:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_SET_VALUE)
        if on:
            exe = get_exe_path()
            if getattr(sys, "frozen", False):
                cmd = f'"{exe}"' + (" --minimized" if minimized else "")
            else:
                cmd = f'"{sys.executable}" "{exe}"' + (" --minimized" if minimized else "")
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except OSError:
                pass
        winreg.CloseKey(k)
    except OSError:
        pass


def open_in_explorer(folder_path: str) -> bool:
    """Open a folder in the OS file explorer."""
    if not folder_path or not os.path.isdir(folder_path):
        return False
    try:
        if sys.platform == "win32":
            os.startfile(folder_path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", folder_path])
        else:
            subprocess.Popen(["xdg-open", folder_path])
        return True
    except Exception:
        return False


# ── High-performance iterative os.scandir() traversal ─────────────────────────


def iter_files_scandir(
    folder: str,
    recursive: bool = True,
    stop_event: threading.Event | None = None,
    skip_dir_cb=None,
):
    """Yield file paths under ``folder`` using iterative os.scandir() (safe on 100k+ files)."""
    if not folder or not os.path.isdir(folder):
        return
    stack = [folder]
    while stack:
        if stop_event and stop_event.is_set():
            return
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if stop_event and stop_event.is_set():
                        return
                    try:
                        if entry.is_file(follow_symlinks=False):
                            yield entry.path
                        elif recursive and entry.is_dir(follow_symlinks=False):
                            if skip_dir_cb is not None and skip_dir_cb(entry.path):
                                continue
                            stack.append(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue


def count_files(folder, recursive=True, stop_event=None, skip_dir_cb=None):
    """Fast non-recursive-stack os.scandir() file counter."""
    total = 0
    for _ in iter_files_scandir(folder, recursive=recursive, stop_event=stop_event, skip_dir_cb=skip_dir_cb):
        total += 1
    return total


# ── Smart Ignore, size filtering, captions, Quiet Hours & CSV/Config helpers ──


def parse_ignore_patterns(raw) -> list[str]:
    """Parse custom ignore patterns from a list or comma/newline-delimited string."""
    if isinstance(raw, (list, tuple, set)):
        items = raw
    else:
        items = re.split(r"[\r\n,;]+", str(raw or ""))
    return [p.strip() for p in items if str(p).strip()]


def parse_extensions(raw) -> list[str]:
    """Normalize custom file extensions into unique lowercase '.ext' entries."""
    if isinstance(raw, (list, tuple, set)):
        tokens = []
        for item in raw:
            tokens.extend(re.split(r"[\r\n,;\s]+", str(item or "")))
    else:
        tokens = re.split(r"[\r\n,;\s]+", str(raw or ""))
    result = []
    seen = set()
    for tok in tokens:
        ext = tok.strip().lower()
        if not ext:
            continue
        if ext.startswith("*."):
            ext = ext[1:]
        elif not ext.startswith("."):
            ext = f".{ext}"
        if len(ext) > 1 and ext not in seen:
            seen.add(ext)
            result.append(ext)
    return result


def merge_ignore_patterns(existing_raw, patterns_to_add) -> list[str]:
    """Merge new ignore patterns into existing ones without case-insensitive duplicates."""
    merged = []
    seen = set()
    for pat in parse_ignore_patterns(existing_raw) + parse_ignore_patterns(patterns_to_add):
        low = pat.lower()
        if low not in seen:
            seen.add(low)
            merged.append(pat)
    return merged


def extract_prunable_dir_names(custom_patterns) -> set[str]:
    """Extract simple directory names from patterns like 'node_modules/*' or '*/.git/*'."""
    prunable = set()
    for pat in parse_ignore_patterns(custom_patterns):
        norm = pat.replace("\\", "/").strip("/")
        parts = [p for p in norm.split("/") if p]
        if len(parts) >= 2 and parts[-1] in {"*", "**"}:
            parent = parts[-2]
            if not any(ch in parent for ch in "*?[") and (len(parts) == 2 or (len(parts) == 3 and parts[0] in {"*", "**"})):
                prunable.add(parent.lower())
    return prunable


def matches_ignore_patterns(path: str, smart_ignore: bool = True, custom_patterns=None) -> bool:
    """Return True if ``path`` should be ignored by Smart Ignore or custom patterns."""
    name = os.path.basename(path)
    name_low = name.lower()
    norm_path = path.replace("\\", "/").lower()
    patterns = []
    if smart_ignore:
        patterns.extend(DEFAULT_SMART_IGNORE_PATTERNS)
    if custom_patterns:
        patterns.extend(parse_ignore_patterns(custom_patterns))
    for pat in patterns:
        pat_low = pat.lower()
        if "/" in pat_low or "\\" in pat_low:
            pat_norm = pat_low.replace("\\", "/")
            if fnmatch.fnmatch(norm_path, pat_norm) or fnmatch.fnmatch(norm_path, f"*/{pat_norm}"):
                return True
        else:
            if fnmatch.fnmatch(name_low, pat_low):
                return True
    return False


def parse_max_age_days(value) -> int:
    """Parse a max file age cutoff specification into non-negative integer days (0 = Off)."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(round(value)))
    text = str(value or "").strip().lower()
    if not text or text in {"off", "all", "none", "unlimited", "0", "0d"} or text.startswith("off"):
        return 0
    m = re.search(r"(\d+)\s*(y|yr|yrs|year|years|d|day|days)?", text)
    if not m:
        return 0
    num = int(m.group(1))
    unit = m.group(2) or "d"
    if unit.startswith("y"):
        return max(0, num * 365)
    return max(0, num)


def format_max_age_days(days) -> str:
    """Format a max file age cutoff (days) for compact display."""
    d = parse_max_age_days(days)
    if d <= 0:
        return "Off"
    if d == 1:
        return "1 day"
    return f"{d} days"


def parse_telegram_thread_id(raw) -> int | None:
    """Parse a Telegram Supergroup Forum Topic / thread ID from an integer, string, or t.me link."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    text = str(raw).strip()
    if not text or text.lower() in {"0", "none", "off", "general"}:
        return None
    # Support t.me/c/<chat_id>/<topic_id>[/<msg_id>] or t.me/<user>/<topic_id>[/<msg_id>]
    m_c = re.search(r"t\.me/c/\d+/(\d+)", text, re.IGNORECASE)
    if m_c:
        val = int(m_c.group(1))
        return val if val > 0 else None
    m_u = re.search(r"t\.me/[A-Za-z0-9_]+/(\d+)", text, re.IGNORECASE)
    if m_u:
        val = int(m_u.group(1))
        return val if val > 0 else None
    if text.lstrip("#").isdigit():
        val = int(text.lstrip("#"))
        return val if val > 0 else None
    return None


def format_telegram_thread_id(value) -> str:
    """Normalize a Telegram topic/thread ID into a clean string (empty if unset)."""
    tid = parse_telegram_thread_id(value)
    return str(tid) if tid is not None else ""


class FileFilter:
    """Centralized filter for extensions, Smart Ignore, custom globs, size bounds, and file age."""

    def __init__(
        self,
        exts=None,
        smart_ignore: bool = True,
        ignore_patterns=None,
        min_size_bytes: int = 0,
        max_size_bytes: int = 0,
        max_age_days: int = 0,
    ):
        self.exts = {e.lower() for e in (exts or [])}
        self.smart_ignore = bool(smart_ignore)
        self.ignore_patterns = parse_ignore_patterns(ignore_patterns)
        self._prunable_dirs = extract_prunable_dir_names(self.ignore_patterns)
        self.min_size_bytes = max(0, int(min_size_bytes or 0))
        self.max_size_bytes = max(0, int(max_size_bytes or 0))
        self.max_age_days = parse_max_age_days(max_age_days)

    def should_descend(self, dir_path: str) -> bool:
        """Return False when a directory matches a directory-level ignore pattern."""
        if not dir_path:
            return False
        base = os.path.basename(os.path.normpath(dir_path)).lower()
        if base in self._prunable_dirs:
            return False
        if self.ignore_patterns:
            probe = os.path.join(dir_path, "_")
            if matches_ignore_patterns(probe, smart_ignore=False, custom_patterns=self.ignore_patterns):
                return False
        return True

    def should_include_path(self, path: str) -> tuple[bool, str]:
        """Fast path-only check (extension + Smart Ignore + custom patterns)."""
        if matches_ignore_patterns(path, self.smart_ignore, self.ignore_patterns):
            return False, "ignored"
        if self.exts and Path(path).suffix.lower() not in self.exts:
            return False, "ext"
        return True, "ok"

    def should_include_file(
        self,
        path: str,
        size: int | None = None,
        mtime: float | None = None,
        now_ts: float | None = None,
    ) -> tuple[bool, str]:
        """Full check including optional min/max size bounds and max file age cutoff."""
        ok, reason = self.should_include_path(path)
        if not ok:
            return False, reason
        if self.min_size_bytes or self.max_size_bytes or self.max_age_days:
            st = None
            if (self.min_size_bytes or self.max_size_bytes) and size is None:
                try:
                    st = os.stat(path)
                    size = int(st.st_size)
                except OSError:
                    return False, "missing"
            if self.min_size_bytes and size < self.min_size_bytes:
                return False, "min_size"
            if self.max_size_bytes and size > self.max_size_bytes:
                return False, "max_size"
            if self.max_age_days > 0:
                if mtime is None:
                    if st is None:
                        try:
                            st = os.stat(path)
                        except OSError:
                            return False, "missing"
                    mtime = float(st.st_mtime)
                now = time.time() if now_ts is None else float(now_ts)
                if (now - float(mtime)) > (self.max_age_days * 86400.0):
                    return False, "max_age"
        return True, "ok"

    def explain(
        self,
        path: str,
        size: int | None = None,
        mtime: float | None = None,
        now_ts: float | None = None,
    ) -> tuple[bool, str]:
        """Return (included, human-readable reason) for a candidate path."""
        sample = str(path or "").strip()
        if not sample:
            return False, "Enter a filename or relative path to test."
        if size is None and mtime is None:
            ok, reason = self.should_include_path(sample)
        else:
            ok, reason = self.should_include_file(sample, size=size, mtime=mtime, now_ts=now_ts)
        if ok:
            return True, "Included — matches active filters"
        reasons = {
            "ignored": "Excluded — matched Smart Ignore or custom ignore pattern",
            "ext": f"Excluded — extension '{Path(sample).suffix.lower() or '(none)'}' not in selected categories",
            "min_size": f"Excluded — smaller than {format_bytes(self.min_size_bytes)} minimum",
            "max_size": f"Excluded — larger than {format_bytes(self.max_size_bytes)} maximum",
            "max_age": f"Excluded — older than {format_max_age_days(self.max_age_days)} cutoff",
            "missing": "Excluded — file is missing or unreadable",
        }
        return False, reasons.get(reason, f"Excluded ({reason})")


_CAPTION_TOKEN_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def build_telegram_caption(
    filename: str,
    size_bytes: int,
    machine_id: str | None = None,
    version: str = VERSION,
    author: str = AUTHOR,
    timestamp: str | None = None,
    template: str | None = None,
    folder: str | None = None,
) -> str:
    """Build an HTML-escaped Telegram caption safe for arbitrary filenames."""
    safe_ver = html.escape(str(version))
    base_name = os.path.basename(str(filename))
    safe_name = html.escape(base_name)
    safe_mid = html.escape(str(machine_id or get_machine_id()))
    safe_author = html.escape(str(author))
    ts_raw = timestamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ts = html.escape(ts_raw)
    tpl = str(template or "").strip()
    if not tpl:
        return (
            f"📦 <b>TelegramBackup {safe_ver}</b>\n"
            f"<code>{safe_name}</code>\n"
            f"📅 {ts}\n"
            f"💾 {format_bytes(size_bytes)}  •  🖥️ <code>{safe_mid}</code>\n"
            f"<i>{safe_author}</i>"
        )
    ts_parts = ts_raw.split(" ", 1)
    date_part = html.escape(ts_parts[0])
    time_part = html.escape(ts_parts[1] if len(ts_parts) > 1 else "")
    folder_raw = folder if folder is not None else os.path.basename(os.path.dirname(str(filename)))
    tokens = {
        "filename": safe_name,
        "size": html.escape(format_bytes(size_bytes)),
        "folder": html.escape(str(folder_raw or "Root")),
        "category": html.escape(classify_file_category(base_name)),
        "date": date_part,
        "time": time_part,
        "timestamp": ts,
        "machine_id": safe_mid,
        "version": safe_ver,
        "author": safe_author,
    }
    return _CAPTION_TOKEN_RE.sub(lambda m: tokens.get(m.group(1), m.group(0)), tpl)


def parse_hhmm(text: str) -> tuple[int, int] | None:
    """Parse 'HH:MM' 24-hour time string into (hour, minute) or None."""
    m = re.match(r"^\s*(\d{1,2})\s*:\s*(\d{2})\s*$", str(text or ""))
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh, mm
    return None


def is_in_quiet_hours(start_str: str, end_str: str, now: datetime | None = None) -> bool:
    """Return True if ``now`` falls inside [start, end), supporting overnight windows."""
    start = parse_hhmm(start_str)
    end = parse_hhmm(end_str)
    if start is None or end is None or start == end:
        return False
    current = now or datetime.now()
    cur_m = current.hour * 60 + current.minute
    start_m = start[0] * 60 + start[1]
    end_m = end[0] * 60 + end[1]
    if start_m < end_m:
        return start_m <= cur_m < end_m
    return cur_m >= start_m or cur_m < end_m


def export_stats_csv(snapshot: dict, path: str, avg_speed: str = "0 KB/s", peak_speed: str = "0 KB/s"):
    """Export Today / Session / All-Time stats snapshot to a CSV file."""
    data = snapshot.get("data", {})
    session = snapshot.get("session", {})
    rows = [
        ("Today", data.get("today", {})),
        ("Current Session", session),
        ("All Time", data.get("all_time", {})),
    ]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "Period", "Date/Started", "Uploaded Files", "Data Bytes",
            "Data Human", "Errors", "Skipped", "Avg Speed", "Peak Speed",
        ])
        for label, bucket in rows:
            b_bytes = int(bucket.get("bytes", 0) or 0)
            date_info = (
                data.get("date", "")
                if label == "Today"
                else (session.get("start_time", "") if label == "Current Session" else "All")
            )
            writer.writerow([
                label,
                date_info,
                int(bucket.get("uploaded", 0) or 0),
                b_bytes,
                format_bytes(b_bytes),
                int(bucket.get("errors", 0) or 0),
                int(bucket.get("skipped", 0) or 0),
                avg_speed if label == "Current Session" else "",
                peak_speed if label == "Current Session" else "",
            ])


def export_config_file(config_dict: dict, path: str):
    """Export configuration dictionary to a JSON file atomically."""
    atomic_write_json(path, config_dict, indent=2)


def import_config_file(path: str) -> dict:
    """Read and validate an exported JSON configuration file."""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("Configuration file must contain a JSON object.")
    return data


MAX_CONFIG_SNAPSHOTS = 5
SENSITIVE_CONFIG_KEYS = ("token", "chat_id", "drive_credentials")
DEFAULT_MIN_FREE_DISK_MB = 500
MIN_FREE_DISK_CHOICES = [
    ("Off", 0),
    ("250 MB", 250),
    ("500 MB", 500),
    ("1 GB", 1024),
    ("2 GB", 2048),
    ("5 GB", 5120),
]


def redact_config_secrets(config_dict: dict | None) -> dict:
    """Return a copy of ``config_dict`` with tokens, chat IDs, and credential paths redacted."""
    copied = json.loads(json.dumps(config_dict or {}))
    for key in SENSITIVE_CONFIG_KEYS:
        if copied.get(key):
            copied[key] = "***REDACTED***"
    return copied


def rotate_config_snapshot(
    config_path: str = CONFIG_FILE,
    max_slots: int = MAX_CONFIG_SNAPSHOTS,
) -> str | None:
    """Rotate rolling ``.bak1``..``.bakN`` snapshots of an existing config file before overwrite."""
    if not config_path or not os.path.isfile(config_path):
        return None
    slots = max(1, int(max_slots or MAX_CONFIG_SNAPSHOTS))
    try:
        if os.path.getsize(config_path) <= 0:
            return None
    except OSError:
        return None
    base = os.path.abspath(config_path)
    try:
        for idx in range(slots - 1, 0, -1):
            src_bak = f"{base}.bak{idx}"
            dst_bak = f"{base}.bak{idx + 1}"
            if os.path.isfile(src_bak):
                os.replace(src_bak, dst_bak)
        slot1 = f"{base}.bak1"
        tmp_snap = f"{slot1}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            shutil.copy2(base, tmp_snap)
            os.replace(tmp_snap, slot1)
            return slot1
        finally:
            if os.path.exists(tmp_snap):
                try:
                    os.unlink(tmp_snap)
                except OSError:
                    pass
    except OSError:
        return None


def list_config_snapshots(
    config_path: str = CONFIG_FILE,
    max_slots: int = MAX_CONFIG_SNAPSHOTS,
) -> list[dict]:
    """List available rolling config snapshot files ordered newest-first (slot 1..N)."""
    if not config_path:
        return []
    base = os.path.abspath(config_path)
    slots = max(1, int(max_slots or MAX_CONFIG_SNAPSHOTS))
    out: list[dict] = []
    for idx in range(1, slots + 1):
        bak_path = f"{base}.bak{idx}"
        if not os.path.isfile(bak_path):
            continue
        try:
            st = os.stat(bak_path)
            size = int(st.st_size)
            mtime = float(st.st_mtime)
        except OSError:
            continue
        parsed = load_cfg(bak_path)
        if not parsed:
            continue
        folders = parsed.get("watch_folders") or []
        out.append({
            "slot": idx,
            "path": bak_path,
            "size": size,
            "mtime": mtime,
            "modified_at": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S"),
            "folders_count": len(folders) if isinstance(folders, list) else 0,
            "theme": str(parsed.get("theme", "dark")),
        })
    return out


def create_recovery_bundle(
    dest_zip: str,
    config_dict: dict | None = None,
    config_path: str = CONFIG_FILE,
    history_path: str = HISTORY_FILE,
    drive_history_path: str | None = None,
    stats_path: str = STATS_FILE,
    include_secrets: bool = False,
) -> dict:
    """Atomically pack portable config, history, stats, and manifest into a recovery ``.zip`` vault."""
    out_abs = os.path.abspath(dest_zip)
    parent = os.path.dirname(out_abs)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_zip = f"{out_abs}.tmp.{os.getpid()}.{threading.get_ident()}"

    raw_cfg = dict(config_dict) if isinstance(config_dict, dict) else load_cfg(config_path)
    cfg_payload = json.loads(json.dumps(raw_cfg)) if include_secrets else redact_config_secrets(raw_cfg)
    included: list[str] = ["manifest.json", "config.json"]

    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("config.json", json.dumps(cfg_payload, indent=2))
            for arc_name, src_path in (
                ("telegram_history.json", history_path),
                ("drive_history.json", drive_history_path or ""),
                ("stats.json", stats_path),
            ):
                if src_path and os.path.isfile(src_path):
                    zf.write(src_path, arcname=arc_name)
                    included.append(arc_name)
            manifest = {
                "app": APP_NAME,
                "version": VERSION,
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "machine_id": get_machine_id(),
                "secrets_included": bool(include_secrets),
                "files": list(included),
            }
            zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        os.replace(tmp_zip, out_abs)
        return {
            "zip_path": out_abs,
            "zip_bytes": os.path.getsize(out_abs),
            "files_included": included,
            "secrets_included": bool(include_secrets),
        }
    finally:
        if os.path.exists(tmp_zip):
            try:
                os.unlink(tmp_zip)
            except OSError:
                pass


def inspect_recovery_bundle(zip_path: str) -> dict:
    """Read manifest and sanitized summary metadata from a recovery vault ``.zip``."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        if "manifest.json" not in names or "config.json" not in names:
            raise ValueError("Invalid TelegramBackup recovery bundle (missing manifest or config).")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        cfg = json.loads(zf.read("config.json").decode("utf-8"))
        return {
            "manifest": manifest,
            "folders_count": len(cfg.get("watch_folders") or []),
            "files": sorted(names),
            "secrets_included": bool(manifest.get("secrets_included", False)),
        }


def parse_min_free_disk_mb(value, default: int = DEFAULT_MIN_FREE_DISK_MB) -> int:
    """Parse a minimum free staging disk guard label or megabyte integer (0 = Off)."""
    if isinstance(value, bool):
        return DEFAULT_MIN_FREE_DISK_MB if value else 0
    if isinstance(value, (int, float)):
        return max(0, int(round(value)))
    text = str(value or "").strip().lower()
    if not text:
        return max(0, int(default))
    if text in {"off", "none", "disabled", "0", "0 mb", "0 gb"}:
        return 0
    for label, mb in MIN_FREE_DISK_CHOICES:
        if text == label.lower():
            return mb
    try:
        if text.endswith("gb"):
            return max(0, int(round(float(text[:-2].strip()) * 1024)))
        if text.endswith("mb"):
            return max(0, int(round(float(text[:-2].strip()))))
        return max(0, int(round(float(text))))
    except (TypeError, ValueError):
        return max(0, int(default))


def format_min_free_disk_mb(mb: int | str | None) -> str:
    """Format a minimum free disk guard megabyte threshold for dropdown display."""
    val = parse_min_free_disk_mb(mb, default=0)
    if val <= 0:
        return "Off"
    for label, preset in MIN_FREE_DISK_CHOICES:
        if preset == val:
            return label
    if val % 1024 == 0:
        return f"{val // 1024} GB"
    return f"{val} MB"


def get_disk_free_mb(path: str | None = None) -> float:
    """Return free disk space in MB for ``path`` (climbing to nearest existing ancestor)."""
    probe = os.path.abspath(str(path or tempfile.gettempdir()))
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    try:
        usage = shutil.disk_usage(probe or os.path.expanduser("~"))
        return round(usage.free / (1024 * 1024), 1)
    except OSError:
        return 0.0


def evaluate_disk_space_guard(free_mb: float | None, threshold_mb: int) -> dict:
    """Evaluate whether staging drive free space is below the safety threshold."""
    thresh = max(0, int(threshold_mb or 0))
    cur = 0.0 if free_mb is None else max(0.0, float(free_mb))
    low = bool(thresh > 0 and free_mb is not None and cur < float(thresh))
    free_lbl = f"{cur / 1024:.1f} GB" if cur >= 1024.0 else f"{cur:.0f} MB"
    return {
        "enabled": thresh > 0,
        "threshold_mb": thresh,
        "free_mb": round(cur, 1),
        "free_label": free_lbl,
        "low": low,
    }


def filter_watch_folders(
    folders: list[str],
    paused_set: set[str] | list[str] | None = None,
    coverage_map: dict | None = None,
    query: str = "",
    status_filter: str = "All",
    exists_fn=None,
) -> list[str]:
    """Filter watched folder paths by query substring and Active/Paused/Pending/Missing status."""
    q = str(query or "").strip().lower()
    st = str(status_filter or "All").strip()
    paused = set(paused_set or ())
    covs = coverage_map or {}
    check_exists = exists_fn or os.path.isdir
    out: list[str] = []
    for folder in (folders or ()):
        if q and q not in str(folder).lower() and q not in os.path.basename(str(folder)).lower():
            continue
        is_paused = folder in paused
        exists = bool(check_exists(folder))
        cov = covs.get(folder) or {}
        pend = int(cov.get("pending_files", 0) or 0)
        if st == "Active" and (is_paused or not exists):
            continue
        elif st == "Paused" and not is_paused:
            continue
        elif st == "Pending" and pend <= 0:
            continue
        elif st == "Missing" and exists:
            continue
        out.append(folder)
    return out


def sort_watch_folders(
    folders: list[str],
    counts_map: dict | None = None,
    coverage_map: dict | None = None,
    sort_mode: str = "Added Order",
) -> list[str]:
    """Return watched folders ordered by Added Order, Pending First, Most Files, or A–Z."""
    mode = str(sort_mode or "Added Order").strip()
    items = list(folders or ())
    counts = counts_map or {}
    covs = coverage_map or {}
    if mode == "Pending First":
        items.sort(key=lambda f: (-int((covs.get(f) or {}).get("pending_files", 0) or 0), f.lower()))
    elif mode == "Most Files":
        items.sort(key=lambda f: (-int(counts.get(f, 0) or 0), f.lower()))
    elif mode == "A–Z":
        items.sort(key=lambda f: (os.path.basename(f).lower() or f.lower(), f.lower()))
    return items


def estimate_eta(remaining_bytes: float, speed_bps: float) -> str:
    """Format a human-friendly ETA string from remaining bytes and speed."""
    rem = float(remaining_bytes or 0)
    spd = float(speed_bps or 0)
    if rem <= 0 or spd <= 0:
        return ""
    secs = rem / spd
    if secs < 1:
        return "<1s left"
    total_s = int(round(secs))
    if total_s < 60:
        return f"~{total_s}s left"
    mins, s = divmod(total_s, 60)
    if mins < 60:
        return f"~{mins}m {s:02d}s left"
    hrs, m = divmod(mins, 60)
    return f"~{hrs}h {m:02d}m left"


QUEUE_STATUS_GROUPS = {
    "Active": {"Waiting", "Uploading", "Retrying", "Paused"},
    "Completed": {"Completed"},
    "Errors": {"Error"},
    "Skipped": {"Skipped", "Duplicate", "Removed"},
}


def filter_queue_items(
    queue_items: dict,
    queue_order: list[str],
    query: str = "",
    status_filter: str = "All",
    dest_filter: str = "All",
) -> list[tuple[str, dict]]:
    """Filter queue entries by search text, status bucket, and destination preserving order."""
    q = str(query or "").strip().lower()
    allowed = QUEUE_STATUS_GROUPS.get(status_filter)
    dest = str(dest_filter or "All").strip()
    if dest in {"", "All", "All Destinations"}:
        dest = "All"
    result = []
    for key in queue_order[-1000:]:
        item = queue_items.get(key)
        if not item:
            continue
        if allowed is not None and item.get("status") not in allowed:
            continue
        if dest != "All" and item.get("destination") != dest:
            continue
        if q:
            hay = f"{os.path.basename(item.get('path', ''))} {item.get('source', '')} {item.get('destination', '')}".lower()
            if q not in hay:
                continue
        result.append((key, item))
    return result


def classify_file_category(path_or_name: str) -> str:
    """Map a file path or filename to a clean FILE_CATS category name (or 'Other')."""
    ext = Path(str(path_or_name or "")).suffix.lower()
    if not ext:
        return "Other"
    for cat_label, exts in FILE_CATS.items():
        if ext in exts:
            parts = cat_label.split(" ", 1)
            return parts[1].strip() if len(parts) > 1 else cat_label
    return "Other"


def sort_queue_items(
    items: list[tuple[str, dict]],
    sort_col: str = "",
    descending: bool = False,
) -> list[tuple[str, dict]]:
    """Sort filtered (key, item) queue tuples by a column name."""
    if not sort_col:
        return list(items)
    key_funcs = {
        "file": lambda pair: os.path.basename(pair[1].get("path", "")).lower(),
        "size": lambda pair: int(pair[1].get("size", 0) or 0),
        "source": lambda pair: str(pair[1].get("source", "")).lower(),
        "destination": lambda pair: str(pair[1].get("destination", "")).lower(),
        "status": lambda pair: str(pair[1].get("status", "")).lower(),
        "progress": lambda pair: float(pair[1].get("progress") or 0.0),
        "retry": lambda pair: int(pair[1].get("retries", 0) or 0),
    }
    key_fn = key_funcs.get(sort_col)
    if key_fn is None:
        return list(items)
    return sorted(items, key=key_fn, reverse=bool(descending))


def truncate_middle(text: str, max_len: int = 48) -> str:
    """Shorten long filenames/labels in the middle so extensions stay visible without resizing widgets."""
    s = str(text or "")
    limit = max(8, int(max_len or 48))
    if len(s) <= limit:
        return s
    keep_left = max(4, (limit - 1) // 2)
    keep_right = max(3, limit - 1 - keep_left)
    return f"{s[:keep_left]}…{s[-keep_right:]}"


def format_queue_progress_cell(progress, status: str = "") -> str:
    """Render a compact visual block progress gauge + percentage for Activity & Queue rows."""
    if progress is None:
        return "—"
    pct = max(0.0, min(1.0, float(progress or 0.0)))
    st = str(status or "")
    if st in {"Uploading", "Completed", "Duplicate"} or pct > 0.0:
        filled = max(0, min(6, int(round(pct * 6))))
        bar = "█" * filled + "░" * (6 - filled)
        return f"{bar} {pct * 100:.0f}%"
    return "0%"


def summarize_queue_items(queue_items: dict) -> dict:
    """Compute live counts and pending bytes across queue items."""
    summary = {
        "total": 0,
        "pending": 0,
        "pending_bytes": 0,
        "completed": 0,
        "errors": 0,
        "skipped": 0,
    }
    active_states = QUEUE_STATUS_GROUPS["Active"]
    skipped_states = QUEUE_STATUS_GROUPS["Skipped"]
    for item in (queue_items or {}).values():
        summary["total"] += 1
        st = item.get("status", "")
        if st in active_states:
            summary["pending"] += 1
            summary["pending_bytes"] += int(item.get("size", 0) or 0)
        elif st == "Completed":
            summary["completed"] += 1
        elif st == "Error":
            summary["errors"] += 1
        elif st in skipped_states:
            summary["skipped"] += 1
    return summary


def clear_upload_history(path: str) -> int:
    """Atomically clear a JSON upload history file and return cleared count."""
    prev = load_hist(path)
    atomic_write_json(path, [])
    return len(prev)


def parse_history_record(raw_key: str, destination: str) -> dict:
    """Parse a raw Telegram or Google Drive history key into display metadata."""
    key_str = str(raw_key or "")
    path = key_str
    meta = ""
    if destination == "Google Drive" and "::" in key_str:
        parts = key_str.rsplit("::", 2)
        if len(parts) == 3:
            path, mtime_raw, size_raw = parts
            size_txt = format_bytes(safe_int(size_raw, 0, 0))
            try:
                dt_txt = datetime.fromtimestamp(float(mtime_raw)).strftime("%Y-%m-%d %H:%M")
                meta = f"{size_txt} • {dt_txt}"
            except (TypeError, ValueError, OSError):
                meta = size_txt
    elif "::" in key_str:
        path, digest = key_str.rsplit("::", 1)
        meta = f"MD5 {digest[:10]}…" if digest else ""
    return {
        "raw_key": key_str,
        "destination": destination,
        "path": path,
        "name": os.path.basename(path) or path,
        "folder": str(Path(path).parent) if path else "",
        "meta": meta,
    }


def load_history_records(
    tg_history_path: str | None = HISTORY_FILE,
    drive_history_path: str | None = None,
) -> list[dict]:
    """Load and merge structured history records from Telegram and Drive JSON stores."""
    records = []
    if tg_history_path:
        for raw_key in load_hist(tg_history_path):
            records.append(parse_history_record(raw_key, "Telegram"))
    if drive_history_path:
        for raw_key in load_hist(drive_history_path):
            records.append(parse_history_record(raw_key, "Google Drive"))
    records.sort(key=lambda r: (r["name"].lower(), r["destination"], r["path"].lower()))
    return records


def remove_history_keys(path: str, keys_to_remove: set[str] | list[str]) -> int:
    """Atomically remove specific keys from a JSON upload history file."""
    targets = set(keys_to_remove or ())
    if not targets or not path:
        return 0
    existing = load_hist(path)
    removed = len(existing.intersection(targets))
    if removed:
        remaining = sorted(existing - targets)
        atomic_write_json(path, remaining)
    return removed


def annotate_history_existence(records: list[dict]) -> list[dict]:
    """Annotate history records with whether their local path still exists on disk."""
    annotated = []
    for rec in (records or []):
        entry = dict(rec)
        fpath = str(entry.get("path", "") or "")
        exists = bool(fpath and os.path.exists(fpath))
        entry["exists"] = exists
        entry["status_label"] = "On disk" if exists else "Missing on disk"
        annotated.append(entry)
    return annotated


def filter_history_records(
    records: list[dict],
    query: str = "",
    dest_filter: str = "All",
    only_missing: bool = False,
) -> list[dict]:
    """Filter history records by text query, destination, or missing-on-disk status."""
    q = str(query or "").strip().lower()
    d_flt = str(dest_filter or "All").strip()
    missing_only = bool(only_missing) or d_flt == "Missing on disk"
    result = []
    for rec in (records or []):
        if missing_only and rec.get("exists", True):
            continue
        if d_flt not in {"", "All", "Missing on disk"} and rec.get("destination") != d_flt:
            continue
        if q:
            path_l = str(rec.get("path", "")).lower()
            name_l = str(rec.get("name", "")).lower()
            if q not in path_l and q not in name_l:
                continue
        result.append(rec)
    return result


def find_missing_history_keys(records: list[dict]) -> tuple[set[str], set[str]]:
    """Return (telegram_missing_keys, drive_missing_keys) for records missing on disk."""
    tg_missing: set[str] = set()
    gd_missing: set[str] = set()
    for rec in (records or []):
        if "exists" in rec:
            exists = bool(rec["exists"])
        else:
            fpath = str(rec.get("path", "") or "")
            exists = bool(fpath and os.path.exists(fpath))
        if exists:
            continue
        raw_key = rec.get("raw_key", "")
        if not raw_key:
            continue
        if rec.get("destination") == "Google Drive":
            gd_missing.add(raw_key)
        else:
            tg_missing.add(raw_key)
    return tg_missing, gd_missing


def export_queue_csv(queue_items: dict, queue_order: list[str], path: str) -> int:
    """Export Activity & Queue diagnostics to a CSV file and return row count."""
    keys = [k for k in (queue_order or []) if k in (queue_items or {})]
    for k in (queue_items or {}):
        if k not in keys:
            keys.append(k)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "File", "Path", "Size", "Size Bytes", "Source",
            "Destination", "Status", "Progress", "Retries", "Updated", "Detail",
        ])
        for key in keys:
            item = queue_items[key]
            fpath = str(item.get("path", ""))
            size_b = int(item.get("size", 0) or 0)
            prog = item.get("progress")
            prog_txt = "" if prog is None else f"{float(prog) * 100:.0f}%"
            writer.writerow([
                os.path.basename(fpath),
                fpath,
                format_bytes(size_b),
                size_b,
                item.get("source", ""),
                item.get("destination", ""),
                item.get("status", ""),
                prog_txt,
                int(item.get("retries", 0) or 0),
                item.get("updated_at", ""),
                item.get("detail", ""),
            ])
    return len(keys)


AUTO_RESCAN_CHOICES = [
    ("Off", 0),
    ("15 min", 15),
    ("30 min", 30),
    ("1 hour", 60),
    ("6 hours", 360),
]

QUEUE_PRIORITY_CHOICES = [
    ("FIFO (Detection Order)", "fifo"),
    ("Smallest Files First", "smallest"),
    ("Largest Files First", "largest"),
]


def format_queue_priority(mode: str | None) -> str:
    """Format an upload queue priority key as a user-facing label."""
    norm = normalize_priority_mode(mode)
    for label, key in QUEUE_PRIORITY_CHOICES:
        if key == norm:
            return label
    return "FIFO (Detection Order)"


def parse_queue_priority(value: str | None) -> str:
    """Parse a queue priority label or key into 'fifo', 'smallest', or 'largest'."""
    return normalize_priority_mode(value)


def format_rescan_interval(minutes: int) -> str:
    """Format an auto-rescan interval in minutes as a friendly label."""
    mins = max(0, int(minutes or 0))
    for label, val in AUTO_RESCAN_CHOICES:
        if val == mins:
            return label
    if mins % 60 == 0:
        hrs = mins // 60
        return f"{hrs} hour" if hrs == 1 else f"{hrs} hours"
    return f"{mins} min"


def parse_rescan_interval(value) -> int:
    """Parse an auto-rescan label or numeric minutes value into integer minutes."""
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value or "").strip().lower()
    if not text or text in {"off", "none", "disabled", "0"}:
        return 0
    for label, mins in AUTO_RESCAN_CHOICES:
        if text == label.lower():
            return mins
    m = re.match(r"^(\d+)\s*(h|hr|hrs|hour|hours)$", text)
    if m:
        return max(0, int(m.group(1)) * 60)
    m = re.match(r"^(\d+)\s*(m|min|mins|minute|minutes)?$", text)
    if m:
        return max(0, int(m.group(1)))
    return 0


def should_run_auto_rescan(
    running: bool,
    paused: bool,
    quiet_paused: bool,
    interval_minutes: int,
    last_scan_ts: float,
    now_ts: float | None = None,
) -> bool:
    """Return True when a periodic catch-up scan should run."""
    if not running or paused or quiet_paused:
        return False
    mins = max(0, int(interval_minutes or 0))
    if mins <= 0:
        return False
    now = time.monotonic() if now_ts is None else float(now_ts)
    return (now - float(last_scan_ts or 0.0)) >= mins * 60.0


DEFAULT_UPLOAD_DELAY_SECONDS = 180

UPLOAD_DELAY_CHOICES = [
    ("Off (Instant)", 0),
    ("30 sec", 30),
    ("1 min", 60),
    ("3 min", 180),
    ("5 min", 300),
    ("10 min", 600),
    ("15 min", 900),
]


def format_upload_delay(seconds: int) -> str:
    """Format a new-file upload grace delay (seconds) for Settings dropdown display."""
    secs = max(0, min(3600, int(seconds or 0)))
    if secs <= 0:
        return "Off (Instant)"
    for label, val in UPLOAD_DELAY_CHOICES:
        if val == secs:
            return label
    if secs < 60:
        return f"{secs} sec"
    if secs % 60 == 0:
        return f"{secs // 60} min"
    return f"{secs // 60}m {secs % 60}s"


def format_upload_delay_compact(seconds: int) -> str:
    """Compact badge label for upload grace delay (e.g. 'Off', '30s', '3m', '5m')."""
    secs = max(0, min(3600, int(seconds or 0)))
    if secs <= 0:
        return "Off"
    if secs < 60:
        return f"{secs}s"
    if secs % 60 == 0:
        return f"{secs // 60}m"
    return f"{secs // 60}m{secs % 60}s"


def parse_upload_delay_seconds(value, default: int = 0) -> int:
    """Parse an upload grace delay label or numeric seconds value (clamped to 0..3600)."""
    if isinstance(value, bool):
        return max(0, min(3600, int(default or 0)))
    if isinstance(value, (int, float)):
        return max(0, min(3600, int(round(value))))
    text = str(value or "").strip().lower()
    if not text:
        return max(0, min(3600, int(default or 0)))
    if text in {"off", "off (instant)", "instant", "none", "disabled", "0", "0s"}:
        return 0
    for label, secs in UPLOAD_DELAY_CHOICES:
        if text == label.lower():
            return secs
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours)$", text)
    if m:
        return max(0, min(3600, int(round(float(m.group(1)) * 3600))))
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(m|min|mins|minute|minutes)$", text)
    if m:
        return max(0, min(3600, int(round(float(m.group(1)) * 60))))
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds)?$", text)
    if m:
        return max(0, min(3600, int(round(float(m.group(1))))))
    return max(0, min(3600, int(default or 0)))


DEFAULT_ECO_WAKE_MINUTES = 30
DEFAULT_ECO_ACTIVE_LIMIT_MINUTES = 2

ECO_WAKE_INTERVAL_CHOICES = [
    ("15 min", 15),
    ("30 min", 30),
    ("1 hour", 60),
    ("2 hours", 120),
]

ECO_ACTIVE_LIMIT_CHOICES = [
    ("1 min", 1),
    ("2 min", 2),
    ("5 min", 5),
    ("10 min", 10),
    ("Unlimited", 0),
]


def format_eco_wake_interval(minutes: int) -> str:
    """Format Eco Sleep-Cycle wake interval in minutes for Settings dropdowns."""
    mins = max(5, min(1440, int(minutes or DEFAULT_ECO_WAKE_MINUTES)))
    for label, val in ECO_WAKE_INTERVAL_CHOICES:
        if val == mins:
            return label
    if mins % 60 == 0:
        hrs = mins // 60
        return f"{hrs} hour" if hrs == 1 else f"{hrs} hours"
    return f"{mins} min"


def parse_eco_wake_minutes(value, default: int = DEFAULT_ECO_WAKE_MINUTES) -> int:
    """Parse an Eco wake interval label or number into clamped minutes (5..1440)."""
    fallback = max(5, min(1440, int(default or DEFAULT_ECO_WAKE_MINUTES)))
    if isinstance(value, bool):
        return fallback
    if isinstance(value, (int, float)):
        return max(5, min(1440, int(round(value))))
    text = str(value or "").strip().lower()
    if not text:
        return fallback
    for label, mins in ECO_WAKE_INTERVAL_CHOICES:
        if text == label.lower():
            return mins
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours)$", text)
    if m:
        return max(5, min(1440, int(round(float(m.group(1)) * 60))))
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(m|min|mins|minute|minutes)?$", text)
    if m:
        return max(5, min(1440, int(round(float(m.group(1))))))
    return fallback


def format_eco_active_limit(minutes: int) -> str:
    """Format the per-wake active upload duty-cycle budget in minutes."""
    mins = max(0, min(60, int(minutes or 0)))
    if mins <= 0:
        return "Unlimited"
    for label, val in ECO_ACTIVE_LIMIT_CHOICES:
        if val == mins:
            return label
    return f"{mins} min"


def parse_eco_active_minutes(value, default: int = DEFAULT_ECO_ACTIVE_LIMIT_MINUTES) -> int:
    """Parse the active duty-cycle limit label or number into minutes (0 = Unlimited, max 60)."""
    fallback = max(0, min(60, int(default if default is not None else DEFAULT_ECO_ACTIVE_LIMIT_MINUTES)))
    if isinstance(value, bool):
        return fallback
    if isinstance(value, (int, float)):
        return max(0, min(60, int(round(value))))
    text = str(value or "").strip().lower()
    if not text:
        return fallback
    if text in {"off", "none", "unlimited", "0", "0m"}:
        return 0
    for label, mins in ECO_ACTIVE_LIMIT_CHOICES:
        if text == label.lower():
            return mins
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(m|min|mins|minute|minutes)?$", text)
    if m:
        return max(0, min(60, int(round(float(m.group(1))))))
    return fallback


def format_eco_countdown(seconds: float) -> str:
    """Format an Eco sleep or active-budget countdown concisely (e.g. '29m', '1m 42s')."""
    secs = max(0, int(round(float(seconds or 0.0))))
    if secs <= 0:
        return "0s"
    hours, rem = divmod(secs, 3600)
    mins, sec = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    if mins >= 10:
        return f"{mins}m"
    if mins > 0:
        return f"{mins}m {sec:02d}s"
    return f"{sec}s"


def evaluate_eco_cycle_state(
    enabled: bool,
    state: str,
    wake_interval_minutes: int = DEFAULT_ECO_WAKE_MINUTES,
    active_limit_minutes: int = DEFAULT_ECO_ACTIVE_LIMIT_MINUTES,
    cycle_started_at: float | None = None,
    next_wake_at: float | None = None,
    active_queue_count: int = 0,
    scan_in_progress: bool = False,
    now_ts: float | None = None,
    idle_drain_seconds: float = 12.0,
) -> dict:
    """Pure state evaluator for Eco Sleep-Cycle wake/sleep transitions & 2-min duty cap."""
    now = time.time() if now_ts is None else float(now_ts)
    wake_m = parse_eco_wake_minutes(wake_interval_minutes)
    limit_m = parse_eco_active_minutes(active_limit_minutes)
    if not enabled:
        return {
            "enabled": False,
            "state": "real_time",
            "wake_minutes": wake_m,
            "active_limit_minutes": limit_m,
            "active_elapsed_seconds": 0.0,
            "active_remaining_seconds": 0.0,
            "sleep_remaining_seconds": 0.0,
            "active_cap_reached": False,
            "should_wake": False,
            "should_sleep_idle": False,
            "badge_label": "Real-Time",
        }

    norm_state = "syncing" if str(state or "").lower() == "syncing" else "sleeping"
    if norm_state == "syncing":
        elapsed = max(0.0, now - float(cycle_started_at)) if cycle_started_at is not None else 0.0
        cap_s = float(limit_m) * 60.0 if limit_m > 0 else 0.0
        rem_s = max(0.0, cap_s - elapsed) if cap_s > 0 else 0.0
        cap_reached = bool(cap_s > 0 and elapsed >= cap_s)
        idle_done = bool(
            not cap_reached
            and not scan_in_progress
            and int(active_queue_count or 0) <= 0
            and elapsed >= max(0.0, float(idle_drain_seconds))
        )
        badge = f"Sync {format_eco_countdown(rem_s)}" if cap_s > 0 else "Eco Sync"
        return {
            "enabled": True,
            "state": "syncing",
            "wake_minutes": wake_m,
            "active_limit_minutes": limit_m,
            "active_elapsed_seconds": elapsed,
            "active_remaining_seconds": rem_s,
            "sleep_remaining_seconds": 0.0,
            "active_cap_reached": cap_reached,
            "should_wake": False,
            "should_sleep_idle": idle_done,
            "badge_label": badge,
        }

    sleep_rem = max(0.0, float(next_wake_at) - now) if next_wake_at is not None else 0.0
    should_wake = bool(next_wake_at is None or now >= float(next_wake_at))
    badge = f"Eco {wake_m}m • {limit_m}m" if limit_m > 0 else f"Eco {wake_m}m"
    return {
        "enabled": True,
        "state": "sleeping",
        "wake_minutes": wake_m,
        "active_limit_minutes": limit_m,
        "active_elapsed_seconds": 0.0,
        "active_remaining_seconds": 0.0,
        "sleep_remaining_seconds": sleep_rem,
        "active_cap_reached": False,
        "should_wake": should_wake,
        "should_sleep_idle": False,
        "badge_label": badge,
    }


AUTO_RETRY_FAILED_CHOICES = [
    ("Off", 0),
    ("5 min", 5),
    ("15 min", 15),
    ("30 min", 30),
    ("1 hour", 60),
]


def format_auto_retry_interval(minutes: int) -> str:
    """Format an automatic failed-upload retry interval (minutes) for display."""
    mins = max(0, int(minutes or 0))
    if mins <= 0:
        return "Off"
    for label, val in AUTO_RETRY_FAILED_CHOICES:
        if val == mins:
            return label
    if mins % 60 == 0:
        hrs = mins // 60
        return f"{hrs} hour" if hrs == 1 else f"{hrs} hours"
    return f"{mins} min"


def parse_auto_retry_minutes(value) -> int:
    """Parse an automatic failed-upload retry label or numeric minutes value."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value or "").strip().lower()
    if not text or text in {"off", "none", "disabled", "0"}:
        return 0
    for label, mins in AUTO_RETRY_FAILED_CHOICES:
        if text == label.lower():
            return mins
    m = re.match(r"^(\d+)\s*(h|hr|hrs|hour|hours)$", text)
    if m:
        return max(0, int(m.group(1)) * 60)
    m = re.match(r"^(\d+)\s*(m|min|mins|minute|minutes)?$", text)
    if m:
        return max(0, int(m.group(1)))
    return 0


def collect_retryable_failed_items(
    queue_items: dict,
    max_batch: int = 100,
    check_exists: bool = True,
) -> list[dict]:
    """Collect unique failed queue items eligible for automatic retry."""
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    limit = max(1, int(max_batch or 100))
    for _key, item in (queue_items or {}).items():
        if not isinstance(item, dict) or item.get("status") != "Error":
            continue
        path = str(item.get("path", "") or "")
        dest = str(item.get("destination", "") or "")
        if not path or not dest:
            continue
        if check_exists and not os.path.isfile(path):
            continue
        sig = (dest, os.path.normcase(os.path.normpath(path)))
        if sig in seen:
            continue
        seen.add(sig)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def should_auto_retry_failed(
    running: bool,
    paused: bool,
    quiet_paused: bool,
    quota_paused: bool,
    snooze_paused: bool,
    network_ok: bool | None,
    interval_minutes: int,
    last_retry_ts: float,
    failed_count: int,
    now_ts: float | None = None,
) -> bool:
    """Return True when the periodic failed-upload recovery sweep should trigger."""
    if not running or paused or quiet_paused or quota_paused or snooze_paused:
        return False
    if network_ok is False:
        return False
    if int(failed_count or 0) <= 0:
        return False
    mins = max(0, int(interval_minutes or 0))
    if mins <= 0:
        return False
    now = time.monotonic() if now_ts is None else float(now_ts)
    return (now - float(last_retry_ts or 0.0)) >= mins * 60.0


DAILY_DIGEST_DEFAULT_TIME = "21:30"

POWER_GUARD_CHOICES = [
    ("Off (Run Always)", "off"),
    ("Pause Anytime on Battery", "any_battery"),
    ("Pause Below 50% Battery", "below_50"),
    ("Pause Below 30% Battery", "below_30"),
    ("Pause Below 20% Battery", "below_20"),
    ("Pause on Windows Battery Saver", "battery_saver"),
]


def parse_power_guard_mode(value) -> str:
    """Normalize a battery/power-guard preset label or key."""
    if isinstance(value, bool):
        return "any_battery" if value else "off"
    text = str(value or "").strip().lower()
    if not text or text in {"off", "none", "disabled", "always", "run always", "off (run always)"}:
        return "off"
    for label, key in POWER_GUARD_CHOICES:
        if text == label.lower() or text == key:
            return key
    if "saver" in text:
        return "battery_saver"
    if "50" in text:
        return "below_50"
    if "30" in text:
        return "below_30"
    if "20" in text:
        return "below_20"
    if "battery" in text or "any" in text:
        return "any_battery"
    return "off"


def format_power_guard_mode(mode) -> str:
    """Format a normalized power-guard mode key into its UI dropdown label."""
    key = parse_power_guard_mode(mode)
    for label, code in POWER_GUARD_CHOICES:
        if code == key:
            return label
    return "Off (Run Always)"


def get_windows_power_status() -> dict:
    """Query AC power / battery charge via Win32 GetSystemPowerStatus (safe on desktops/POSIX)."""
    fallback = {
        "supported": False,
        "on_ac": True,
        "on_battery": False,
        "has_battery": False,
        "battery_pct": None,
        "battery_saver": False,
    }
    if sys.platform != "win32":
        return fallback
    try:
        class _SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_ubyte),
                ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", ctypes.c_uint32),
                ("BatteryFullLifeTime", ctypes.c_uint32),
            ]

        st = _SYSTEM_POWER_STATUS()
        kernel32 = ctypes.windll.kernel32
        fn = kernel32.GetSystemPowerStatus
        fn.argtypes = [ctypes.POINTER(_SYSTEM_POWER_STATUS)]
        fn.restype = ctypes.c_int
        if not fn(ctypes.byref(st)):
            return fallback
        has_bat = not ((st.BatteryFlag & 128) or st.BatteryFlag == 255)
        pct = int(st.BatteryLifePercent) if (has_bat and 0 <= st.BatteryLifePercent <= 100) else None
        if st.ACLineStatus == 0:
            on_ac, on_bat = False, True
        else:
            on_ac, on_bat = True, False
        saver = bool(st.SystemStatusFlag & 1)
        return {
            "supported": True,
            "on_ac": on_ac,
            "on_battery": on_bat,
            "has_battery": has_bat,
            "battery_pct": pct,
            "battery_saver": saver,
        }
    except Exception:
        return fallback


def evaluate_power_guard(
    mode: str,
    power_status: dict | None = None,
    overridden_date: str | None = None,
    today_str: str | None = None,
) -> dict:
    """Evaluate whether uploads should pause due to AC/battery power conditions."""
    norm_mode = parse_power_guard_mode(mode)
    st = dict(power_status or {"supported": False, "on_ac": True, "on_battery": False, "has_battery": False, "battery_pct": None, "battery_saver": False})
    today = today_str or date.today().isoformat()
    overridden = bool(norm_mode != "off" and overridden_date == today)
    on_bat = bool(st.get("on_battery", False))
    bat_pct = st.get("battery_pct")
    bat_saver = bool(st.get("battery_saver", False))

    if norm_mode == "off":
        return {
            "enabled": False,
            "mode": "off",
            "paused": False,
            "overridden": False,
            "on_battery": on_bat,
            "battery_pct": bat_pct,
            "battery_saver": bat_saver,
            "reason": "",
        }

    triggered = False
    reason = ""
    if norm_mode == "any_battery" and on_bat:
        triggered = True
        pct_txt = f" ({bat_pct}%)" if bat_pct is not None else ""
        reason = f"Running on battery{pct_txt}"
    elif norm_mode in {"below_50", "below_30", "below_20"} and on_bat:
        thresh = int(norm_mode.split("_")[1])
        if bat_pct is not None and int(bat_pct) < thresh:
            triggered = True
            reason = f"Battery {bat_pct}% below {thresh}% guard"
    elif norm_mode == "battery_saver" and bat_saver:
        triggered = True
        pct_txt = f" ({bat_pct}%)" if bat_pct is not None else ""
        reason = f"Windows Battery Saver active{pct_txt}"

    paused = bool(triggered and not overridden)
    return {
        "enabled": True,
        "mode": norm_mode,
        "paused": paused,
        "overridden": overridden,
        "on_battery": on_bat,
        "battery_pct": bat_pct,
        "battery_saver": bat_saver,
        "reason": reason,
    }


def should_send_daily_digest(
    enabled: bool,
    hhmm: str,
    last_sent_date: str | None = None,
    now_dt: datetime | None = None,
    weekdays_only: bool = False,
    tg_enabled: bool = True,
    tg_configured: bool = True,
) -> bool:
    """Return True when the scheduled daily Telegram backup digest should be sent."""
    if not enabled or not tg_enabled or not tg_configured:
        return False
    parsed = parse_hhmm(hhmm)
    if parsed is None:
        return False
    cur = now_dt or datetime.now()
    if weekdays_only and cur.weekday() >= 5:
        return False
    if last_sent_date == cur.date().isoformat():
        return False
    return (cur.hour * 60 + cur.minute) >= (parsed[0] * 60 + parsed[1])


def build_telegram_digest_message(
    snapshot: dict,
    *,
    machine_id: str = "",
    version: str = VERSION,
    active_folders: int = 0,
    total_folders: int = 0,
    coverage_pct: float | None = None,
    queue_pending: int = 0,
    queue_errors: int = 0,
    destinations: str = "Telegram",
    health: str = "Healthy",
    power_note: str = "",
    now_dt: datetime | None = None,
) -> str:
    """Format an HTML-safe Telegram daily backup summary digest message."""
    cur = now_dt or datetime.now()
    snap = snapshot or {}
    today_d = (snap.get("data") or {}).get("today") or {}
    ses_d = (snap.get("data") or {}).get("session") or {}
    all_d = (snap.get("data") or {}).get("all_time") or {}

    t_cnt = int(today_d.get("count", 0) or 0)
    t_bytes = format_bytes(int(today_d.get("bytes", 0) or 0))
    s_cnt = int(ses_d.get("count", 0) or 0)
    s_bytes = format_bytes(int(ses_d.get("bytes", 0) or 0))
    a_cnt = int(all_d.get("count", 0) or 0)
    a_bytes = format_bytes(int(all_d.get("bytes", 0) or 0))
    skips = int(snap.get("skipped", 0) or 0)
    errs = max(int(snap.get("errors", 0) or 0), int(queue_errors or 0))

    cov_line = f"{coverage_pct:.0f}%" if coverage_pct is not None else "—"
    mid = html.escape(str(machine_id or get_machine_id()))
    ver = html.escape(str(version or VERSION))
    dest_esc = html.escape(str(destinations or "Telegram"))
    hlth_esc = html.escape(str(health or "Healthy"))
    h_ico = "✅" if health == "Healthy" else ("🔴" if health == "Offline" else "⚠️")

    lines = [
        f"📊 <b>TelegramBackup {ver} — Daily Digest</b>",
        f"🖥️ <code>{mid}</code>  •  📅 {cur.strftime('%Y-%m-%d %H:%M')}",
        "",
        f"• <b>Today:</b> {t_cnt:,} file(s) ({t_bytes})",
        f"• <b>Session:</b> {s_cnt:,} file(s) ({s_bytes})  •  Skipped: {skips:,}  •  Errors: {errs:,}",
        f"• <b>All-Time:</b> {a_cnt:,} file(s) ({a_bytes})",
        f"• <b>Folders:</b> {int(active_folders):,}/{int(total_folders):,} active  •  Coverage: <b>{cov_line}</b>",
        f"• <b>Pending Queue:</b> {int(queue_pending):,}  •  Destinations: {dest_esc}",
        f"• <b>Health:</b> {h_ico} {hlth_esc}",
    ]
    if power_note:
        lines.append(f"• <b>Power & Mode:</b> {html.escape(str(power_note))}")
    return "\n".join(lines)


def should_run_scheduled_scan(
    running: bool,
    paused: bool,
    quiet_paused: bool,
    enabled: bool,
    hhmm: str,
    last_run_date: str | None = None,
    now_dt: datetime | None = None,
    weekdays_only: bool = False,
) -> bool:
    """Return True when the daily scheduled auto-scan should fire for today."""
    if not running or paused or quiet_paused or not enabled:
        return False
    parsed = parse_hhmm(hhmm)
    if parsed is None:
        return False
    cur = now_dt or datetime.now()
    if weekdays_only and cur.weekday() >= 5:
        return False
    today_iso = cur.date().isoformat()
    if last_run_date == today_iso:
        return False
    cur_m = cur.hour * 60 + cur.minute
    target_m = parsed[0] * 60 + parsed[1]
    return cur_m >= target_m


def extract_latest_history_index(
    tg_history=None,
    drive_history=None,
) -> tuple[dict[str, set[str]], dict[str, set[tuple[float, int]]]]:
    """Build per-path hash/version indices from Telegram and Drive history keys without disk I/O."""
    tg_hashes: dict[str, set[str]] = {}
    gd_versions: dict[str, set[tuple[float, int]]] = {}
    for raw_key in (tg_history or ()):
        s = str(raw_key or "")
        if "::" not in s:
            continue
        path, hval = s.rsplit("::", 1)
        if path and hval:
            norm = os.path.normcase(os.path.normpath(path))
            tg_hashes.setdefault(norm, set()).add(hval)
    for raw_key in (drive_history or ()):
        s = str(raw_key or "")
        parts = s.rsplit("::", 2)
        if len(parts) != 3:
            continue
        path, m_raw, sz_raw = parts
        if not path:
            continue
        try:
            m_val = float(m_raw)
            sz_val = int(sz_raw)
        except (TypeError, ValueError):
            continue
        norm = os.path.normcase(os.path.normpath(path))
        gd_versions.setdefault(norm, set()).add((m_val, sz_val))
    return tg_hashes, gd_versions


def extract_history_paths(tg_history=None, drive_history=None) -> tuple[set[str], set[str]]:
    """Extract normalized backed-up file paths from Telegram and Drive history keys without disk I/O."""
    tg_paths: set[str] = set()
    gd_paths: set[str] = set()
    for raw_key in (tg_history or ()):
        s = str(raw_key or "")
        path = s.rsplit("::", 1)[0] if "::" in s else s
        if path:
            tg_paths.add(os.path.normcase(os.path.normpath(path)))
    for raw_key in (drive_history or ()):
        s = str(raw_key or "")
        parts = s.rsplit("::", 2)
        path = parts[0] if len(parts) == 3 else (s.rsplit("::", 1)[0] if "::" in s else s)
        if path:
            gd_paths.add(os.path.normcase(os.path.normpath(path)))
    return tg_paths, gd_paths


def normalize_folder_dest_mode(mode: str | None) -> str:
    """Normalize per-folder destination routing mode to 'both', 'telegram', or 'drive'."""
    raw = str(mode or "").strip().lower()
    if raw in {"telegram", "tg", "telegram only", "tg only"}:
        return "telegram"
    if raw in {"drive", "gd", "google drive", "drive only", "google drive only"}:
        return "drive"
    return "both"


def format_folder_dest_label(mode: str | None) -> str:
    """Return user-friendly label for a per-folder destination routing mode."""
    return FOLDER_DEST_LABELS[normalize_folder_dest_mode(mode)]


def match_folder_dest_mode(
    path_or_folder: str,
    folder_destinations: dict | None = None,
    watch_folders=None,
) -> str:
    """Find the most specific configured destination mode for a file or watched folder."""
    if not path_or_folder or not isinstance(folder_destinations, dict) or not folder_destinations:
        return "both"
    target = os.path.normcase(os.path.normpath(str(path_or_folder)))
    best_len = -1
    best_mode = "both"
    for root_raw, raw_mode in folder_destinations.items():
        if not root_raw:
            continue
        root_norm = os.path.normcase(os.path.normpath(str(root_raw)))
        if target == root_norm or target.startswith(root_norm + os.sep):
            if len(root_norm) > best_len:
                best_len = len(root_norm)
                best_mode = normalize_folder_dest_mode(raw_mode)
    return best_mode


def resolve_folder_route(
    path_or_folder: str,
    folder_destinations: dict | None = None,
    watch_folders=None,
    tg_enabled: bool = True,
    drive_enabled: bool = False,
) -> tuple[bool, bool]:
    """Resolve effective (use_telegram, use_drive) booleans for a path or folder."""
    mode = match_folder_dest_mode(path_or_folder, folder_destinations, watch_folders)
    if mode == "telegram":
        return bool(tg_enabled), False
    if mode == "drive":
        return False, bool(drive_enabled)
    return bool(tg_enabled), bool(drive_enabled)


def _match_folder_mapping_value(path_or_folder: str, mapping: dict | None):
    """Return the most specific configured mapping value for ``path_or_folder``."""
    if not path_or_folder or not isinstance(mapping, dict) or not mapping:
        return None
    target = os.path.normcase(os.path.normpath(str(path_or_folder)))
    best_len = -1
    best_val = None
    for root_raw, val in mapping.items():
        if not root_raw:
            continue
        root_norm = os.path.normcase(os.path.normpath(str(root_raw)))
        if target == root_norm or target.startswith(root_norm + os.sep):
            if len(root_norm) > best_len:
                best_len = len(root_norm)
                best_val = val
    return best_val


def resolve_folder_thread(
    path_or_folder: str,
    folder_threads: dict | None = None,
    default_thread_id: int | str | None = None,
) -> int | None:
    """Resolve effective Telegram Forum Topic / message_thread_id for a path or folder."""
    matched = _match_folder_mapping_value(path_or_folder, folder_threads)
    tid = parse_telegram_thread_id(matched)
    if tid is not None:
        return tid
    return parse_telegram_thread_id(default_thread_id)


def resolve_folder_filter(
    path_or_folder: str,
    base_filter: FileFilter,
    folder_ignore_patterns: dict | None = None,
) -> FileFilter:
    """Return a FileFilter merged with per-folder custom ignore rules when applicable."""
    extra_raw = _match_folder_mapping_value(path_or_folder, folder_ignore_patterns)
    extra_pats = parse_ignore_patterns(extra_raw)
    if not extra_pats:
        return base_filter
    merged = merge_ignore_patterns(base_filter.ignore_patterns, extra_pats)
    return FileFilter(
        exts=base_filter.exts,
        smart_ignore=base_filter.smart_ignore,
        ignore_patterns=merged,
        min_size_bytes=base_filter.min_size_bytes,
        max_size_bytes=base_filter.max_size_bytes,
        max_age_days=base_filter.max_age_days,
    )


def filter_command_palette_entries(entries: list[dict], query: str = "") -> list[dict]:
    """Filter command palette actions by case-insensitive substring across title, category, and keywords."""
    q = str(query or "").strip().lower()
    if not q:
        return list(entries or ())
    tokens = q.split()
    out = []
    for entry in (entries or ()):
        hay = " ".join(
            str(entry.get(k, "") or "")
            for k in ("title", "category", "keywords", "shortcut")
        ).lower()
        if all(tok in hay for tok in tokens):
            out.append(entry)
    return out


def compute_folder_coverage(
    folder: str,
    file_filter: FileFilter,
    recursive: bool = True,
    tg_paths: set[str] | None = None,
    gd_paths: set[str] | None = None,
    tg_enabled: bool = True,
    drive_enabled: bool = False,
    stop_event: threading.Event | None = None,
    folder_destinations: dict | None = None,
    split_large_files: bool = False,
    folder_ignore_patterns: dict | None = None,
) -> dict:
    """Compute fast non-blocking folder backup coverage using path-index lookup."""
    stats = {
        "total_files": 0,
        "eligible_files": 0,
        "backed_up_files": 0,
        "pending_files": 0,
        "pending_bytes": 0,
        "coverage_pct": 100.0,
    }
    if not folder or not os.path.isdir(folder):
        stats["coverage_pct"] = 0.0
        return stats
    f_tg, f_gd = resolve_folder_route(
        folder,
        folder_destinations,
        tg_enabled=tg_enabled,
        drive_enabled=drive_enabled,
    )
    eff_filter = resolve_folder_filter(folder, file_filter, folder_ignore_patterns)
    tg_set = tg_paths or set()
    gd_set = gd_paths or set()
    skip_dir = lambda d: not eff_filter.should_descend(d)
    for fpath in iter_files_scandir(folder, recursive=recursive, stop_event=stop_event, skip_dir_cb=skip_dir):
        if stop_event and stop_event.is_set():
            break
        stats["total_files"] += 1
        if not f_tg and not f_gd:
            continue
        ok_path, _ = eff_filter.should_include_path(fpath)
        if not ok_path:
            continue
        try:
            st = os.stat(fpath)
            size = int(st.st_size)
            mtime = float(st.st_mtime)
        except OSError:
            continue
        ok_file, _ = eff_filter.should_include_file(fpath, size=size, mtime=mtime)
        if not ok_file or size == 0:
            continue
        oversized_tg = bool(f_tg and size > MAX_SIZE and not split_large_files)
        if oversized_tg and not f_gd:
            continue
        stats["eligible_files"] += 1
        norm_p = os.path.normcase(os.path.normpath(fpath))
        tg_ok = (not f_tg) or oversized_tg or (norm_p in tg_set)
        gd_ok = (not f_gd) or (norm_p in gd_set)
        if tg_ok and gd_ok:
            stats["backed_up_files"] += 1
        else:
            stats["pending_files"] += 1
            stats["pending_bytes"] += size
    if stats["eligible_files"] > 0:
        stats["coverage_pct"] = (stats["backed_up_files"] / stats["eligible_files"]) * 100.0
    return stats


def preview_backup_scan(
    folders,
    file_filter: FileFilter,
    recursive: bool = True,
    tg_history: set | None = None,
    drive_history: set | None = None,
    tg_enabled: bool = True,
    drive_enabled: bool = False,
    stop_event: threading.Event | None = None,
    max_samples: int = 50,
    folder_destinations: dict | None = None,
    split_large_files: bool = False,
    folder_ignore_patterns: dict | None = None,
) -> dict:
    """Perform a non-destructive dry-run scan of folders and classify files."""
    summary = {
        "total_files": 0,
        "total_bytes": 0,
        "eligible_files": 0,
        "eligible_bytes": 0,
        "duplicate_files": 0,
        "oversized_telegram": 0,
        "empty_files": 0,
        "filtered_out": 0,
        "unreadable_files": 0,
        "pruned_dirs": 0,
        "filtered_reasons": {"ignored": 0, "ext": 0, "min_size": 0, "max_size": 0, "max_age": 0},
        "sample_eligible": [],
        "cancelled": False,
    }
    tg_hist = tg_history or set()
    gd_hist = drive_history or set()

    for folder in (folders or []):
        if stop_event and stop_event.is_set():
            summary["cancelled"] = True
            break
        if not folder or not os.path.isdir(folder):
            continue
        eff_filter = resolve_folder_filter(folder, file_filter, folder_ignore_patterns)

        def _skip_dir(dpath: str, ef=eff_filter) -> bool:
            if not ef.should_descend(dpath):
                summary["pruned_dirs"] += 1
                return True
            return False

        f_tg, f_gd = resolve_folder_route(
            folder,
            folder_destinations,
            tg_enabled=tg_enabled,
            drive_enabled=drive_enabled,
        )
        for fpath in iter_files_scandir(folder, recursive=recursive, stop_event=stop_event, skip_dir_cb=_skip_dir):
            if stop_event and stop_event.is_set():
                summary["cancelled"] = True
                break
            summary["total_files"] += 1
            ok_path, reason = eff_filter.should_include_path(fpath)
            if not ok_path:
                summary["filtered_out"] += 1
                summary["filtered_reasons"][reason] = summary["filtered_reasons"].get(reason, 0) + 1
                continue
            try:
                st = os.stat(fpath)
                size = int(st.st_size)
                mtime = st.st_mtime
            except OSError:
                summary["unreadable_files"] += 1
                continue
            summary["total_bytes"] += size
            ok_file, f_reason = eff_filter.should_include_file(fpath, size=size, mtime=mtime)
            if not ok_file:
                summary["filtered_out"] += 1
                summary["filtered_reasons"][f_reason] = summary["filtered_reasons"].get(f_reason, 0) + 1
                continue
            if size == 0:
                summary["empty_files"] += 1
                continue
            if not f_tg and not f_gd:
                continue

            raw_oversized_tg = bool(f_tg and size > MAX_SIZE)
            oversized_tg = bool(raw_oversized_tg and not split_large_files)
            split_tg = bool(raw_oversized_tg and split_large_files)
            if oversized_tg:
                summary["oversized_telegram"] += 1

            tg_dup = False
            if f_tg and not oversized_tg and tg_hist:
                try:
                    tg_dup = f"{fpath}::{fhash(fpath)}" in tg_hist
                except OSError:
                    summary["unreadable_files"] += 1
                    continue

            gd_dup = bool(f_gd and gd_hist and f"{fpath}::{mtime}::{size}" in gd_hist)
            tg_needs = bool(f_tg and not oversized_tg and not tg_dup)
            gd_needs = bool(f_gd and not gd_dup)

            if not tg_needs and not gd_needs:
                if (f_tg and tg_dup) or (f_gd and gd_dup):
                    summary["duplicate_files"] += 1
                continue

            summary["eligible_files"] += 1
            summary["eligible_bytes"] += size
            if len(summary["sample_eligible"]) < max_samples:
                summary["sample_eligible"].append({
                    "path": fpath,
                    "name": os.path.basename(fpath),
                    "size": size,
                    "oversized_tg": oversized_tg,
                    "split_tg": split_tg,
                })
    return summary


def collect_pending_files(
    folders,
    file_filter: FileFilter,
    recursive: bool = True,
    tg_paths: set[str] | None = None,
    gd_paths: set[str] | None = None,
    tg_enabled: bool = True,
    drive_enabled: bool = False,
    limit: int = 500,
    stop_event: threading.Event | None = None,
    folder_destinations: dict | None = None,
    split_large_files: bool = False,
    folder_ignore_patterns: dict | None = None,
) -> dict:
    """Collect unbacked eligible files across folders without reading file contents.

    Uses normalized path-index sets from ``extract_history_paths`` and directory
    pruning from ``FileFilter.should_descend`` so large trees scan smoothly off
    the Tk main thread.
    """
    result = {
        "items": [],
        "total_pending": 0,
        "total_bytes": 0,
        "oversized_tg": 0,
        "truncated": False,
        "cancelled": False,
    }
    if not tg_enabled and not drive_enabled:
        return result
    tg_set = tg_paths or set()
    gd_set = gd_paths or set()
    max_items = max(1, int(limit or 500))

    for folder in (folders or []):
        if stop_event and stop_event.is_set():
            result["cancelled"] = True
            break
        if not folder or not os.path.isdir(folder):
            continue
        f_tg, f_gd = resolve_folder_route(
            folder,
            folder_destinations,
            tg_enabled=tg_enabled,
            drive_enabled=drive_enabled,
        )
        if not f_tg and not f_gd:
            continue
        eff_filter = resolve_folder_filter(folder, file_filter, folder_ignore_patterns)
        skip_dir = lambda d, ef=eff_filter: not ef.should_descend(d)
        for fpath in iter_files_scandir(folder, recursive=recursive, stop_event=stop_event, skip_dir_cb=skip_dir):
            if stop_event and stop_event.is_set():
                result["cancelled"] = True
                break
            ok_path, _ = eff_filter.should_include_path(fpath)
            if not ok_path:
                continue
            try:
                st = os.stat(fpath)
                size = int(st.st_size)
                mtime = float(st.st_mtime)
            except OSError:
                continue
            ok_file, _ = eff_filter.should_include_file(fpath, size=size, mtime=mtime)
            if not ok_file or size == 0:
                continue
            raw_oversized_tg = bool(f_tg and size > MAX_SIZE)
            oversized_tg = bool(raw_oversized_tg and not split_large_files)
            split_tg = bool(raw_oversized_tg and split_large_files)
            if oversized_tg and not f_gd:
                continue
            norm_p = os.path.normcase(os.path.normpath(fpath))
            missing_tg = bool(f_tg and not oversized_tg and norm_p not in tg_set)
            missing_gd = bool(f_gd and norm_p not in gd_set)
            if not missing_tg and not missing_gd:
                continue

            result["total_pending"] += 1
            result["total_bytes"] += size
            if oversized_tg:
                result["oversized_tg"] += 1

            if len(result["items"]) < max_items:
                if missing_tg and missing_gd:
                    dest_label = "TG (Split) + Drive" if split_tg else "TG + Drive"
                elif missing_tg:
                    dest_label = "Telegram (Split)" if split_tg else "Telegram"
                elif oversized_tg:
                    dest_label = "Drive (>50MB)"
                else:
                    dest_label = "Google Drive"
                result["items"].append({
                    "path": fpath,
                    "name": os.path.basename(fpath),
                    "folder": str(Path(fpath).parent),
                    "size": size,
                    "category": classify_file_category(fpath),
                    "missing_tg": missing_tg,
                    "missing_gd": missing_gd,
                    "oversized_tg": oversized_tg,
                    "split_tg": split_tg,
                    "dest_label": dest_label,
                })
            else:
                result["truncated"] = True
    return result


def filter_pending_files(items: list[dict], query: str = "", dest_filter: str = "All") -> list[dict]:
    """Filter pending-file records by search query and destination/size filter."""
    q = str(query or "").strip().lower()
    df = str(dest_filter or "All").strip()
    out = []
    for item in (items or ()):
        if df == "Telegram" and not item.get("missing_tg"):
            continue
        if df == "Google Drive" and not item.get("missing_gd"):
            continue
        if df == ">50 MB (TG Skip)" and not item.get("oversized_tg"):
            continue
        if q:
            hay = f"{item.get('name', '')} {item.get('folder', '')} {item.get('path', '')} {item.get('category', '')}".lower()
            if q not in hay:
                continue
        out.append(item)
    return out


def evaluate_backup_readiness(
    watch_folders: list[str],
    paused_folders: set[str] | list[str] | None = None,
    tg_enabled: bool = True,
    tg_configured: bool = False,
    drive_enabled: bool = False,
    drive_configured: bool = False,
    drive_pkg_ok: bool = True,
    running: bool = False,
    paused: bool = False,
    quiet_paused: bool = False,
    network_ok: bool | None = True,
    queue_pending: int = 0,
    queue_errors: int = 0,
    queue_warning: int = 2500,
    tg_live_ok: bool | None = None,
    tg_live_note: str = "",
    drive_live_ok: bool | None = None,
    drive_live_note: str = "",
    missing_history_count: int | None = None,
    writable_paths: list[str] | None = None,
    daily_quota_mb: int = 0,
    today_bytes: int = 0,
    quota_overridden_date: str | None = None,
    snooze_until: float | None = None,
    auto_retry_failed_minutes: int = 0,
    eco_mode_enabled: bool = False,
    eco_state: str = "real_time",
    eco_wake_minutes: int = DEFAULT_ECO_WAKE_MINUTES,
    eco_active_limit_minutes: int = DEFAULT_ECO_ACTIVE_LIMIT_MINUTES,
    power_guard_mode: str = "off",
    power_status: dict | None = None,
    power_overridden_date: str | None = None,
    min_free_disk_mb: int = 0,
    disk_free_mb: float | None = None,
) -> dict:
    """Evaluate overall backup readiness and produce actionable diagnostic checks."""
    folders = list(watch_folders or [])
    paused_set = set(paused_folders or ())
    checks = []

    # 1. Watched Folders
    if not folders:
        checks.append({
            "id": "folders",
            "title": "Watched Folders",
            "status": "err",
            "detail": "No backup folders configured yet.",
            "action": "open_folders",
        })
    else:
        missing_dirs = [f for f in folders if not os.path.isdir(f)]
        active_dirs = [f for f in folders if f not in paused_set and os.path.isdir(f)]
        if missing_dirs:
            checks.append({
                "id": "folders",
                "title": "Watched Folders",
                "status": "warn",
                "detail": f"{len(missing_dirs)} of {len(folders)} folder(s) missing/disconnected: {os.path.basename(missing_dirs[0]) or missing_dirs[0]}",
                "action": "open_folders",
            })
        elif not active_dirs:
            checks.append({
                "id": "folders",
                "title": "Watched Folders",
                "status": "warn",
                "detail": f"All {len(folders)} watched folder(s) are currently paused.",
                "action": "open_folders",
            })
        else:
            paused_note = f" ({len(paused_set & set(folders))} paused)" if (paused_set & set(folders)) else ""
            checks.append({
                "id": "folders",
                "title": "Watched Folders",
                "status": "ok",
                "detail": f"{len(active_dirs)} active folder(s) ready{paused_note}.",
                "action": "",
            })

    # 2. Destinations & Credentials
    if not tg_enabled and not drive_enabled:
        checks.append({
            "id": "destinations",
            "title": "Backup Destinations",
            "status": "err",
            "detail": "Both Telegram and Google Drive are disabled.",
            "action": "open_destinations",
        })
    else:
        dest_issues = []
        dest_notes = []
        if tg_enabled:
            if not tg_configured:
                dest_issues.append("Telegram Bot Token or Chat ID is missing")
            elif tg_live_ok is False:
                dest_issues.append(f"Telegram API check failed{': ' + tg_live_note if tg_live_note else ''}")
            elif tg_live_ok is True:
                dest_notes.append(f"Telegram verified{f' ({tg_live_note})' if tg_live_note else ''}")
            else:
                dest_notes.append("Telegram configured")
        if drive_enabled:
            if not drive_pkg_ok:
                dest_issues.append("Google Drive client libraries are not installed")
            elif not drive_configured:
                dest_issues.append("Google Drive credentials JSON is missing")
            elif drive_live_ok is False:
                dest_issues.append(f"Google Drive check failed{': ' + drive_live_note if drive_live_note else ''}")
            elif drive_live_ok is True:
                dest_notes.append(f"Google Drive verified{f' ({drive_live_note})' if drive_live_note else ''}")
            else:
                dest_notes.append("Google Drive configured")
        if dest_issues:
            checks.append({
                "id": "destinations",
                "title": "Backup Destinations",
                "status": "err",
                "detail": "; ".join(dest_issues) + ".",
                "action": "open_settings",
            })
        else:
            checks.append({
                "id": "destinations",
                "title": "Backup Destinations",
                "status": "ok",
                "detail": " • ".join(dest_notes) + ".",
                "action": "",
            })

    # 3. Network Connectivity
    if network_ok is False:
        checks.append({
            "id": "network",
            "title": "Network Connectivity",
            "status": "err",
            "detail": "Internet unreachable — uploads pause automatically until connection returns.",
            "action": "",
        })
    elif network_ok is None:
        checks.append({
            "id": "network",
            "title": "Network Connectivity",
            "status": "warn",
            "detail": "Offline pause check disabled or skipped.",
            "action": "",
        })
    else:
        checks.append({
            "id": "network",
            "title": "Network Connectivity",
            "status": "ok",
            "detail": "Internet endpoints reachable.",
            "action": "",
        })

    # 4. Engine & Queue Health
    q_err = int(queue_errors or 0)
    q_pend = int(queue_pending or 0)
    q_warn = max(1, int(queue_warning or 2500))
    if q_err > 0:
        checks.append({
            "id": "queue_engine",
            "title": "Engine & Queue",
            "status": "warn",
            "detail": f"{q_err:,} failed upload(s) in Activity & Queue waiting for retry.",
            "action": "retry_failed",
        })
    elif q_pend >= q_warn:
        checks.append({
            "id": "queue_engine",
            "title": "Engine & Queue",
            "status": "warn",
            "detail": f"Queue backlog ({q_pend:,}) reached warning limit ({q_warn:,}).",
            "action": "open_activity",
        })
    elif not running:
        checks.append({
            "id": "queue_engine",
            "title": "Engine & Queue",
            "status": "warn",
            "detail": "Backup engine is stopped — press Start Backup to watch folders.",
            "action": "start_backup",
        })
    elif paused or quiet_paused:
        snooze_info = evaluate_snooze_state(snooze_until)
        if quiet_paused:
            reason = "Quiet Hours active"
            act = "resume_or_override"
        elif snooze_info["active"]:
            reason = f"Snoozed ({snooze_info['remaining_label']} remaining)"
            act = "cancel_snooze"
        else:
            reason = "Paused by user"
            act = "resume_or_override"
        checks.append({
            "id": "queue_engine",
            "title": "Engine & Queue",
            "status": "warn",
            "detail": f"{reason} ({q_pend:,} pending in queue).",
            "action": act,
        })
    else:
        retry_m = parse_auto_retry_minutes(auto_retry_failed_minutes)
        retry_note = f" Auto-retry failed: {format_auto_retry_interval(retry_m)}." if retry_m > 0 else ""
        if eco_mode_enabled:
            cap_txt = f", {eco_active_limit_minutes}m cap" if int(eco_active_limit_minutes or 0) > 0 else ""
            eco_note = (
                f"Eco Sleep ({eco_wake_minutes}m interval{cap_txt}) — "
                + ("Deep Sleep (~0% CPU)" if eco_state == "sleeping" else "Active sync cycle")
            )
            detail_msg = f"{eco_note} ({q_pend:,} pending, 0 failed).{retry_note}"
        else:
            detail_msg = f"Watching live ({q_pend:,} pending, 0 failed).{retry_note}"
        checks.append({
            "id": "queue_engine",
            "title": "Engine & Queue",
            "status": "ok",
            "detail": detail_msg,
            "action": "",
        })

    # 5. Local History & Config Stores
    unwritable = []
    for p in (writable_paths or ()):
        parent = os.path.dirname(os.path.abspath(p))
        if parent and os.path.isdir(parent) and not os.access(parent, os.W_OK):
            unwritable.append(os.path.basename(p) or p)
    miss_hist = int(missing_history_count or 0)
    if unwritable:
        checks.append({
            "id": "storage_history",
            "title": "Local History & Config",
            "status": "err",
            "detail": f"Directory not writable for: {', '.join(unwritable)}.",
            "action": "",
        })
    elif miss_hist > 0:
        checks.append({
            "id": "storage_history",
            "title": "Local History & Config",
            "status": "warn",
            "detail": f"{miss_hist:,} history record(s) reference files missing on disk (safe to prune).",
            "action": "open_history",
        })
    else:
        checks.append({
            "id": "storage_history",
            "title": "Local History & Config",
            "status": "ok",
            "detail": "Config, history, and stats stores are healthy and writable.",
            "action": "",
        })

    # 6. Daily Upload Quota (optional check when enabled)
    q_info = evaluate_daily_quota(today_bytes, daily_quota_mb, overridden_date=quota_overridden_date)
    if q_info["enabled"]:
        if q_info["paused"]:
            checks.append({
                "id": "daily_quota",
                "title": "Daily Upload Quota",
                "status": "warn",
                "detail": (
                    f"Daily quota reached ({format_bytes(q_info['used_bytes'])} / "
                    f"{format_data_quota(q_info['quota_mb'])}) — uploads paused until midnight."
                ),
                "action": "override_quota",
            })
        elif q_info["overridden"]:
            checks.append({
                "id": "daily_quota",
                "title": "Daily Upload Quota",
                "status": "ok",
                "detail": (
                    f"Overridden for today ({format_bytes(q_info['used_bytes'])} used vs "
                    f"{format_data_quota(q_info['quota_mb'])} limit)."
                ),
                "action": "",
            })
        else:
            checks.append({
                "id": "daily_quota",
                "title": "Daily Upload Quota",
                "status": "ok",
                "detail": (
                    f"{format_bytes(q_info['used_bytes'])} of {format_data_quota(q_info['quota_mb'])} "
                    f"used today ({q_info['pct'] * 100:.0f}%)."
                ),
                "action": "",
            })

    # 7. Laptop AC/Battery Power Guard (optional check when enabled)
    p_info = evaluate_power_guard(power_guard_mode, power_status, overridden_date=power_overridden_date)
    if p_info["enabled"]:
        pct_note = f"{p_info['battery_pct']}%" if p_info["battery_pct"] is not None else "unknown%"
        if p_info["paused"]:
            checks.append({
                "id": "power_guard",
                "title": "AC / Battery Power Guard",
                "status": "warn",
                "detail": f"{p_info['reason']} — uploads paused until AC power returns.",
                "action": "override_power",
            })
        elif p_info["overridden"]:
            checks.append({
                "id": "power_guard",
                "title": "AC / Battery Power Guard",
                "status": "ok",
                "detail": f"Battery guard overridden for today ({'On Battery ' + pct_note if p_info['on_battery'] else 'AC Power'}).",
                "action": "",
            })
        else:
            src_txt = f"On Battery ({pct_note})" if p_info["on_battery"] else (f"AC Power ({pct_note})" if p_info["battery_pct"] is not None else "AC Power")
            checks.append({
                "id": "power_guard",
                "title": "AC / Battery Power Guard",
                "status": "ok",
                "detail": f"{format_power_guard_mode(p_info['mode'])} active — currently on {src_txt}.",
                "action": "",
            })

    # 8. Staging & OS Drive Free Disk Space (optional check when threshold > 0)
    d_info = evaluate_disk_space_guard(disk_free_mb, min_free_disk_mb)
    if d_info["enabled"]:
        if d_info["low"]:
            checks.append({
                "id": "disk_space",
                "title": "Staging Disk Space Guard",
                "status": "warn",
                "detail": f"Only {d_info['free_label']} free on staging drive (below {format_min_free_disk_mb(d_info['threshold_mb'])} guard) — archive/split staging paused.",
                "action": "open_settings",
            })
        else:
            checks.append({
                "id": "disk_space",
                "title": "Staging Disk Space Guard",
                "status": "ok",
                "detail": f"{d_info['free_label']} free on staging drive (guard: {format_min_free_disk_mb(d_info['threshold_mb'])}).",
                "action": "",
            })

    passed = sum(1 for c in checks if c["status"] == "ok")
    warnings = sum(1 for c in checks if c["status"] == "warn")
    errors = sum(1 for c in checks if c["status"] == "err")
    if network_ok is False:
        overall = "Offline"
    elif errors > 0 or warnings > 0:
        overall = "Attention"
    else:
        overall = "Healthy"
    score = int(round((passed / max(1, len(checks))) * 100))
    return {
        "overall": overall,
        "score": score,
        "passed": passed,
        "warnings": warnings,
        "errors": errors,
        "checks": checks,
    }


def format_diagnostics_report(report: dict) -> str:
    """Format a secret-free human-readable diagnostic report for clipboard/export."""
    lines = [
        f"TelegramBackup {VERSION} — System Health Report",
        f"Overall Status: {report.get('overall', 'Unknown')} ({report.get('score', 0)}% ready)",
        f"Summary: {report.get('passed', 0)} passed, {report.get('warnings', 0)} warning(s), {report.get('errors', 0)} error(s)",
        "-" * 56,
    ]
    badge = {"ok": "[OK]", "warn": "[WARN]", "err": "[ERR]"}
    for chk in report.get("checks", []):
        st = badge.get(chk.get("status"), "[INFO]")
        lines.append(f"{st} {chk.get('title', '')}: {chk.get('detail', '')}")
    return "\n".join(lines)


def _partial_file_hash(path: str, chunk_size: int = 65536) -> str:
    """Compute a fast MD5 signature from head + tail chunks for pre-filtering size collisions."""
    h = hashlib.md5()
    sz = os.path.getsize(path)
    with open(path, "rb") as handle:
        h.update(handle.read(chunk_size))
        if sz > chunk_size * 2:
            handle.seek(max(0, sz - chunk_size))
            h.update(handle.read(chunk_size))
    return h.hexdigest()


def scan_duplicate_files(
    folders,
    file_filter: FileFilter | None = None,
    recursive: bool = True,
    stop_event: threading.Event | None = None,
    max_groups: int = 250,
    tg_paths: set[str] | None = None,
    gd_paths: set[str] | None = None,
    folder_ignore_patterns: dict | None = None,
) -> dict:
    """Find identical non-empty files across watched folders using size -> partial -> full MD5.

    Never modifies or deletes any files on disk. Respects ``FileFilter`` directory
    pruning when provided so ignored trees like ``node_modules`` or ``.git`` are skipped.
    """
    result = {
        "groups": [],
        "total_groups": 0,
        "total_duplicate_files": 0,
        "total_wasted_bytes": 0,
        "scanned_files": 0,
        "truncated": False,
        "cancelled": False,
    }
    by_size: dict[int, list[str]] = {}
    seen_paths: set[str] = set()
    tg_set = tg_paths or set()
    gd_set = gd_paths or set()

    for folder in (folders or []):
        if stop_event and stop_event.is_set():
            result["cancelled"] = True
            return result
        if not folder or not os.path.isdir(folder):
            continue
        eff_filter = resolve_folder_filter(folder, file_filter, folder_ignore_patterns) if file_filter is not None else None
        skip_dir = (lambda d, ef=eff_filter: not ef.should_descend(d)) if eff_filter is not None else None
        for fpath in iter_files_scandir(folder, recursive=recursive, stop_event=stop_event, skip_dir_cb=skip_dir):
            if stop_event and stop_event.is_set():
                result["cancelled"] = True
                return result
            norm_p = os.path.normcase(os.path.normpath(fpath))
            if norm_p in seen_paths:
                continue
            seen_paths.add(norm_p)
            if eff_filter is not None:
                ok_path, _ = eff_filter.should_include_path(fpath)
                if not ok_path:
                    continue
            try:
                st = os.stat(fpath)
                sz = int(st.st_size)
                mtime = float(st.st_mtime)
            except OSError:
                continue
            if sz <= 0:
                continue
            if eff_filter is not None:
                ok_file, _ = eff_filter.should_include_file(fpath, size=sz, mtime=mtime)
                if not ok_file:
                    continue
            result["scanned_files"] += 1
            by_size.setdefault(sz, []).append(fpath)

    groups = []
    for sz, paths in by_size.items():
        if len(paths) < 2:
            continue
        if stop_event and stop_event.is_set():
            result["cancelled"] = True
            break
        partial_buckets: dict[str, list[str]] = {}
        for p in paths:
            try:
                partial_buckets.setdefault(_partial_file_hash(p), []).append(p)
            except OSError:
                continue
        for p_paths in partial_buckets.values():
            if len(p_paths) < 2:
                continue
            full_buckets: dict[str, list[str]] = {}
            for p in p_paths:
                if stop_event and stop_event.is_set():
                    result["cancelled"] = True
                    break
                try:
                    full_buckets.setdefault(fhash(p), []).append(p)
                except OSError:
                    continue
            for digest, dup_paths in full_buckets.items():
                if len(dup_paths) < 2:
                    continue
                ordered = sorted(dup_paths, key=lambda x: os.path.normcase(x))
                wasted = sz * (len(ordered) - 1)
                entries = []
                for p in ordered:
                    norm_p = os.path.normcase(os.path.normpath(p))
                    entries.append({
                        "path": p,
                        "name": os.path.basename(p),
                        "folder": str(Path(p).parent),
                        "in_tg": norm_p in tg_set,
                        "in_gd": norm_p in gd_set,
                    })
                groups.append({
                    "hash": digest,
                    "size": sz,
                    "count": len(entries),
                    "wasted_bytes": wasted,
                    "paths": entries,
                })

    groups.sort(key=lambda g: (-g["wasted_bytes"], -g["size"], -g["count"]))
    result["total_groups"] = len(groups)
    result["total_duplicate_files"] = sum(g["count"] - 1 for g in groups)
    result["total_wasted_bytes"] = sum(g["wasted_bytes"] for g in groups)
    limit = max(1, int(max_groups or 250))
    if len(groups) > limit:
        result["groups"] = groups[:limit]
        result["truncated"] = True
    else:
        result["groups"] = groups
    return result


def export_duplicates_csv(report: dict, path: str) -> int:
    """Export duplicate-file analysis results to CSV and return the number of rows written."""
    rows = 0
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "Group", "MD5", "File Size Bytes", "File Size", "Copies",
            "Wasted Bytes", "File Name", "Folder", "Full Path", "In Telegram", "In Google Drive",
        ])
        for g_idx, grp in enumerate(report.get("groups", []), start=1):
            sz = int(grp.get("size", 0) or 0)
            wasted = int(grp.get("wasted_bytes", 0) or 0)
            copies = int(grp.get("count", 0) or 0)
            digest = grp.get("hash", "")
            for entry in grp.get("paths", []):
                writer.writerow([
                    g_idx,
                    digest,
                    sz,
                    format_bytes(sz),
                    copies,
                    wasted,
                    entry.get("name", ""),
                    entry.get("folder", ""),
                    entry.get("path", ""),
                    "Yes" if entry.get("in_tg") else "No",
                    "Yes" if entry.get("in_gd") else "No",
                ])
                rows += 1
    return rows


def detect_modified_files(
    folders,
    file_filter: FileFilter,
    recursive: bool = True,
    tg_history: set | None = None,
    drive_history: set | None = None,
    tg_enabled: bool = True,
    drive_enabled: bool = False,
    limit: int = 500,
    stop_event: threading.Event | None = None,
    folder_destinations: dict | None = None,
    split_large_files: bool = False,
    folder_ignore_patterns: dict | None = None,
) -> dict:
    """Detect previously backed-up eligible files whose disk content changed since backup."""
    report = {
        "items": [],
        "total_modified": 0,
        "total_bytes": 0,
        "checked_tracked": 0,
        "truncated": False,
        "cancelled": False,
    }
    if not tg_enabled and not drive_enabled:
        return report
    tg_hashes, gd_versions = extract_latest_history_index(tg_history, drive_history)
    if not tg_hashes and not gd_versions:
        return report
    max_items = max(1, int(limit or 500))

    for folder in (folders or []):
        if stop_event and stop_event.is_set():
            report["cancelled"] = True
            break
        if not folder or not os.path.isdir(folder):
            continue
        f_tg, f_gd = resolve_folder_route(
            folder,
            folder_destinations,
            tg_enabled=tg_enabled,
            drive_enabled=drive_enabled,
        )
        if not f_tg and not f_gd:
            continue
        eff_filter = resolve_folder_filter(folder, file_filter, folder_ignore_patterns)
        skip_dir = lambda d, ef=eff_filter: not ef.should_descend(d)
        for fpath in iter_files_scandir(folder, recursive=recursive, stop_event=stop_event, skip_dir_cb=skip_dir):
            if stop_event and stop_event.is_set():
                report["cancelled"] = True
                break
            ok_path, _ = eff_filter.should_include_path(fpath)
            if not ok_path:
                continue
            try:
                st = os.stat(fpath)
                size = int(st.st_size)
                mtime = float(st.st_mtime)
            except OSError:
                continue
            ok_file, _ = eff_filter.should_include_file(fpath, size=size, mtime=mtime)
            if not ok_file or size == 0:
                continue
            oversized_tg = bool(f_tg and size > MAX_SIZE and not split_large_files)
            if oversized_tg and not f_gd:
                continue
            norm_p = os.path.normcase(os.path.normpath(fpath))
            tracked_tg = bool(f_tg and not oversized_tg and norm_p in tg_hashes)
            tracked_gd = bool(f_gd and norm_p in gd_versions)
            if not tracked_tg and not tracked_gd:
                continue
            report["checked_tracked"] += 1

            changed_tg = False
            if tracked_tg:
                try:
                    cur_hash = fhash(fpath)
                except OSError:
                    continue
                changed_tg = cur_hash not in tg_hashes[norm_p]

            changed_gd = False
            if tracked_gd:
                changed_gd = not any(
                    abs(rec_m - mtime) < 1e-6 and rec_sz == size
                    for rec_m, rec_sz in gd_versions[norm_p]
                )

            if not changed_tg and not changed_gd:
                continue

            report["total_modified"] += 1
            report["total_bytes"] += size
            if len(report["items"]) < max_items:
                if changed_tg and changed_gd:
                    dest_label = "TG + Drive"
                elif changed_tg:
                    dest_label = "Telegram"
                else:
                    dest_label = "Google Drive"
                report["items"].append({
                    "path": fpath,
                    "name": os.path.basename(fpath),
                    "folder": str(Path(fpath).parent),
                    "size": size,
                    "mtime": mtime,
                    "modified_at": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M"),
                    "category": classify_file_category(fpath),
                    "changed_tg": changed_tg,
                    "changed_gd": changed_gd,
                    "oversized_tg": oversized_tg,
                    "dest_label": dest_label,
                })
            else:
                report["truncated"] = True
    return report


def filter_modified_files(items: list[dict], query: str = "", dest_filter: str = "All") -> list[dict]:
    """Filter modified-since-backup file records by search query and destination."""
    q = str(query or "").strip().lower()
    df = str(dest_filter or "All").strip()
    out = []
    for item in (items or ()):
        if df == "Telegram" and not item.get("changed_tg"):
            continue
        if df == "Google Drive" and not item.get("changed_gd"):
            continue
        if q:
            hay = f"{item.get('name', '')} {item.get('folder', '')} {item.get('path', '')} {item.get('category', '')}".lower()
            if q not in hay:
                continue
        out.append(item)
    return out


def export_modified_csv(report: dict, path: str) -> int:
    """Export modified-since-backup file records to CSV; returns rows written."""
    rows = 0
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["File", "Size Bytes", "Size", "Modified At", "Category", "Needs Re-Backup", "Folder", "Full Path"])
        for item in report.get("items", []):
            writer.writerow([
                item.get("name", ""),
                int(item.get("size", 0) or 0),
                format_bytes(item.get("size", 0)),
                item.get("modified_at", ""),
                item.get("category", ""),
                item.get("dest_label", ""),
                item.get("folder", ""),
                item.get("path", ""),
            ])
            rows += 1
    return rows


def analyze_storage_footprint(
    folders,
    file_filter: FileFilter,
    recursive: bool = True,
    stop_event: threading.Event | None = None,
    top_n: int = 25,
    folder_ignore_patterns: dict | None = None,
) -> dict:
    """Analyze local storage footprint by category, folder, and largest eligible files off-thread."""
    report = {
        "total_files": 0,
        "total_bytes": 0,
        "eligible_files": 0,
        "eligible_bytes": 0,
        "filtered_files": 0,
        "filtered_bytes": 0,
        "oversized_tg_files": 0,
        "oversized_tg_bytes": 0,
        "empty_files": 0,
        "pruned_dirs": 0,
        "by_category": [],
        "by_folder": [],
        "largest_files": [],
        "cancelled": False,
    }
    cat_map: dict[str, dict] = {}
    folder_rows: list[dict] = []
    heap: list[tuple[int, int, dict]] = []
    limit = max(1, int(top_n or 25))
    seq = 0

    for folder in (folders or []):
        if stop_event and stop_event.is_set():
            report["cancelled"] = True
            break
        if not folder or not os.path.isdir(folder):
            continue
        eff_filter = resolve_folder_filter(folder, file_filter, folder_ignore_patterns)

        def _skip_dir(dpath: str, ef=eff_filter) -> bool:
            if not ef.should_descend(dpath):
                report["pruned_dirs"] += 1
                return True
            return False

        f_stat = {
            "folder": folder,
            "files": 0,
            "bytes": 0,
            "eligible_files": 0,
            "eligible_bytes": 0,
            "oversized_tg_files": 0,
        }
        for fpath in iter_files_scandir(folder, recursive=recursive, stop_event=stop_event, skip_dir_cb=_skip_dir):
            if stop_event and stop_event.is_set():
                report["cancelled"] = True
                break
            report["total_files"] += 1
            f_stat["files"] += 1
            try:
                st = os.stat(fpath)
                size = int(st.st_size)
                mtime = float(st.st_mtime)
            except OSError:
                continue
            report["total_bytes"] += size
            f_stat["bytes"] += size
            ok_path, _ = eff_filter.should_include_path(fpath)
            if not ok_path:
                report["filtered_files"] += 1
                report["filtered_bytes"] += size
                continue
            ok_file, _ = eff_filter.should_include_file(fpath, size=size, mtime=mtime)
            if not ok_file:
                report["filtered_files"] += 1
                report["filtered_bytes"] += size
                continue
            if size == 0:
                report["empty_files"] += 1
                continue
            oversized = size > MAX_SIZE
            report["eligible_files"] += 1
            report["eligible_bytes"] += size
            f_stat["eligible_files"] += 1
            f_stat["eligible_bytes"] += size
            if oversized:
                report["oversized_tg_files"] += 1
                report["oversized_tg_bytes"] += size
                f_stat["oversized_tg_files"] += 1

            cat = classify_file_category(fpath)
            bucket = cat_map.setdefault(cat, {"category": cat, "files": 0, "bytes": 0})
            bucket["files"] += 1
            bucket["bytes"] += size

            seq += 1
            entry = {
                "path": fpath,
                "name": os.path.basename(fpath),
                "folder": str(Path(fpath).parent),
                "size": size,
                "category": cat,
                "oversized_tg": oversized,
            }
            if len(heap) < limit:
                heapq.heappush(heap, (size, seq, entry))
            elif size > heap[0][0]:
                heapq.heapreplace(heap, (size, seq, entry))
        folder_rows.append(f_stat)

    denom = max(1, report["eligible_bytes"])
    cats_sorted = sorted(cat_map.values(), key=lambda c: (-c["bytes"], -c["files"], c["category"]))
    for c in cats_sorted:
        c["share"] = c["bytes"] / denom
    report["by_category"] = cats_sorted
    report["by_folder"] = sorted(folder_rows, key=lambda r: (-r["bytes"], r["folder"]))
    report["largest_files"] = [item[2] for item in sorted(heap, key=lambda x: (-x[0], x[1]))]
    return report


def export_footprint_csv(report: dict, path: str) -> int:
    """Export storage footprint breakdown and largest files to CSV; returns rows written."""
    rows = 0
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "Section", "Name / Category", "Files", "Size Bytes", "Size",
            "Share %", "Telegram >50MB", "Folder", "Full Path",
        ])
        for cat in report.get("by_category", []):
            writer.writerow([
                "Category",
                cat.get("category", ""),
                int(cat.get("files", 0) or 0),
                int(cat.get("bytes", 0) or 0),
                format_bytes(cat.get("bytes", 0)),
                f"{float(cat.get('share', 0.0)) * 100:.1f}%",
                "",
                "",
                "",
            ])
            rows += 1
        for frow in report.get("by_folder", []):
            writer.writerow([
                "Folder",
                os.path.basename(frow.get("folder", "")) or frow.get("folder", ""),
                int(frow.get("eligible_files", 0) or 0),
                int(frow.get("eligible_bytes", 0) or 0),
                format_bytes(frow.get("eligible_bytes", 0)),
                "",
                int(frow.get("oversized_tg_files", 0) or 0),
                frow.get("folder", ""),
                frow.get("folder", ""),
            ])
            rows += 1
        for item in report.get("largest_files", []):
            writer.writerow([
                "Largest File",
                item.get("name", ""),
                1,
                int(item.get("size", 0) or 0),
                format_bytes(item.get("size", 0)),
                "",
                "Yes (>50MB)" if item.get("oversized_tg") else "No",
                item.get("folder", ""),
                item.get("path", ""),
            ])
            rows += 1
    return rows


def filter_recent_transfers(records: list[dict], query: str = "", dest_filter: str = "All") -> list[dict]:
    """Filter persisted recent transfer records by search query and destination."""
    q = str(query or "").strip().lower()
    df = str(dest_filter or "All").strip()
    out = []
    for rec in (records or ()):
        if not isinstance(rec, dict):
            continue
        dest = str(rec.get("destination", "") or "")
        if df not in ("", "All", "All Destinations") and dest != df:
            continue
        if q:
            hay = f"{rec.get('name', '')} {rec.get('path', '')} {dest} {rec.get('category', '')}".lower()
            if q not in hay:
                continue
        out.append(rec)
    return out


def generate_backup_audit_report(
    stats_snapshot: dict | None,
    watch_folders: list[str] | None,
    folder_coverage: dict | None = None,
    folder_destinations: dict | None = None,
    tg_enabled: bool = True,
    drive_enabled: bool = False,
    queue_summary: dict | None = None,
    health: str = "Healthy",
    version: str = VERSION,
    machine_id: str | None = None,
    daily_quota_mb: int = 0,
) -> dict:
    """Build a secret-free structured audit report summarizing backup status, coverage, and transfers."""
    snap = stats_snapshot if isinstance(stats_snapshot, dict) else {}
    data = snap.get("data", {}) if isinstance(snap.get("data"), dict) else {}
    all_time = data.get("all_time", {}) if isinstance(data.get("all_time"), dict) else {}
    today = data.get("today", {}) if isinstance(data.get("today"), dict) else {}
    cov_map = folder_coverage if isinstance(folder_coverage, dict) else {}
    dest_map = folder_destinations if isinstance(folder_destinations, dict) else {}
    q_sum = queue_summary if isinstance(queue_summary, dict) else {}

    all_up = int(all_time.get("uploaded", 0) or 0)
    all_err = int(all_time.get("errors", 0) or 0)
    all_bytes = int(all_time.get("bytes", 0) or 0)
    success_rate = round((all_up / max(1, all_up + all_err)) * 100.0, 1) if (all_up + all_err) > 0 else 100.0

    folders_out = []
    for folder in (watch_folders or ()):
        c = cov_map.get(folder) if isinstance(cov_map.get(folder), dict) else {}
        mode = normalize_folder_dest_mode(dest_map.get(folder, "both"))
        folders_out.append({
            "folder": str(folder),
            "exists": os.path.isdir(folder) if folder else False,
            "route": format_folder_dest_label(mode),
            "eligible_files": int(c.get("eligible_files", 0) or 0),
            "backed_up_files": int(c.get("backed_up_files", 0) or 0),
            "pending_files": int(c.get("pending_files", 0) or 0),
            "coverage_pct": round(float(c.get("coverage_pct", 0.0) or 0.0), 1),
        })

    by_dest = []
    raw_dest = data.get("by_destination", {})
    if isinstance(raw_dest, dict):
        for d_name, d_info in sorted(raw_dest.items()):
            if not isinstance(d_info, dict):
                continue
            by_dest.append({
                "destination": str(d_name),
                "uploaded": int(d_info.get("uploaded", 0) or 0),
                "bytes": int(d_info.get("bytes", 0) or 0),
                "errors": int(d_info.get("errors", 0) or 0),
            })

    by_cat = []
    raw_cat = data.get("by_category", {})
    if isinstance(raw_cat, dict):
        for c_name, c_info in raw_cat.items():
            if not isinstance(c_info, dict):
                continue
            by_cat.append({
                "category": str(c_name),
                "uploaded": int(c_info.get("uploaded", 0) or 0),
                "bytes": int(c_info.get("bytes", 0) or 0),
            })
        by_cat.sort(key=lambda r: (r["bytes"], r["uploaded"]), reverse=True)

    raw_recent = data.get("recent_transfers", [])
    recent = [dict(r) for r in reversed(raw_recent) if isinstance(r, dict)][:200]

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "version": str(version or VERSION),
        "machine_id": str(machine_id or get_machine_id()),
        "health": str(health or "Healthy"),
        "destinations_active": [
            name for name, on in (("Telegram", tg_enabled), ("Google Drive", drive_enabled)) if on
        ],
        "summary": {
            "today_uploaded": int(today.get("uploaded", 0) or 0),
            "today_bytes": int(today.get("bytes", 0) or 0),
            "all_time_uploaded": all_up,
            "all_time_bytes": all_bytes,
            "all_time_errors": all_err,
            "all_time_skipped": int(all_time.get("skipped", 0) or 0),
            "success_rate_pct": success_rate,
            "queue_pending": int(q_sum.get("pending", 0) or 0),
            "queue_errors": int(q_sum.get("errors", 0) or 0),
            "watched_folders": len(folders_out),
            "daily_quota_mb": parse_data_quota(daily_quota_mb),
        },
        "folders": folders_out,
        "by_destination": by_dest,
        "by_category": by_cat,
        "recent_transfers": recent,
    }


def export_backup_report_md(report: dict, path: str) -> int:
    """Export a secret-free Markdown backup audit report; returns recent transfer rows written."""
    s = report.get("summary", {})
    lines = [
        f"# TelegramBackup {report.get('version', VERSION)} — Backup Audit Report",
        "",
        f"- **Generated:** {report.get('generated_at', '')}",
        f"- **Machine ID:** `{report.get('machine_id', '')}`",
        f"- **Health:** {report.get('health', 'Healthy')}",
        f"- **Active Destinations:** {', '.join(report.get('destinations_active', [])) or 'None'}",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Today Uploaded | {s.get('today_uploaded', 0):,} ({format_bytes(s.get('today_bytes', 0))}) |",
        f"| All-Time Uploaded | {s.get('all_time_uploaded', 0):,} ({format_bytes(s.get('all_time_bytes', 0))}) |",
        f"| Success Rate | {s.get('success_rate_pct', 100.0):.1f}% |",
        f"| All-Time Errors / Skipped | {s.get('all_time_errors', 0):,} / {s.get('all_time_skipped', 0):,} |",
        f"| Watched Folders | {s.get('watched_folders', 0):,} |",
        "",
        "## Watched Folders",
        "",
        "| Folder | Status | Route | Backed Up / Eligible | Coverage |",
        "|---|---|---|---|---|",
    ]
    for f in report.get("folders", []):
        st = "Active" if f.get("exists") else "Missing"
        lines.append(
            f"| `{f.get('folder', '')}` | {st} | {f.get('route', '')} | "
            f"{f.get('backed_up_files', 0):,} / {f.get('eligible_files', 0):,} | {f.get('coverage_pct', 0.0):.1f}% |"
        )
    if not report.get("folders"):
        lines.append("| _None configured_ | — | — | — | — |")

    lines.extend(["", "## Recent Transfers", "", "| Timestamp | File | Size | Destination | Category |", "|---|---|---|---|---|"])
    recent = report.get("recent_transfers", [])
    for rec in recent:
        lines.append(
            f"| {rec.get('timestamp', '')} | `{rec.get('name', '')}` | "
            f"{format_bytes(rec.get('size', 0))} | {rec.get('destination', '')} | {rec.get('category', '')} |"
        )
    if not recent:
        lines.append("| — | _No recent transfers recorded yet_ | — | — | — |")

    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return len(recent)


def export_backup_report_html(report: dict, path: str) -> int:
    """Export a self-contained HTML backup audit report; returns recent transfer rows written."""
    s = report.get("summary", {})
    esc = html.escape
    folder_rows = "\n".join(
        f"<tr><td><code>{esc(str(f.get('folder', '')))}</code></td>"
        f"<td>{'Active' if f.get('exists') else 'Missing'}</td>"
        f"<td>{esc(str(f.get('route', '')))}</td>"
        f"<td>{int(f.get('backed_up_files', 0)):,} / {int(f.get('eligible_files', 0)):,}</td>"
        f"<td><div class='bar'><span style='width:{min(100.0, max(0.0, float(f.get('coverage_pct', 0.0)))):.1f}%'></span></div> "
        f"{float(f.get('coverage_pct', 0.0)):.1f}%</td></tr>"
        for f in report.get("folders", [])
    ) or "<tr><td colspan='5'>No watched folders configured</td></tr>"

    recent = report.get("recent_transfers", [])
    recent_rows = "\n".join(
        f"<tr><td>{esc(str(r.get('timestamp', '')))}</td>"
        f"<td><strong>{esc(str(r.get('name', '')))}</strong><br><small>{esc(str(r.get('path', '')))}</small></td>"
        f"<td>{esc(format_bytes(r.get('size', 0)))}</td>"
        f"<td>{esc(str(r.get('destination', '')))}</td>"
        f"<td>{esc(str(r.get('category', '')))}</td></tr>"
        for r in recent
    ) or "<tr><td colspan='5'>No recent transfers recorded yet</td></tr>"

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>TelegramBackup {esc(str(report.get('version', VERSION)))} — Audit Report</title>
<style>
  body {{ font-family: 'Segoe UI', system-ui, sans-serif; background: #080c14; color: #eef4fc; margin: 0; padding: 28px; }}
  .wrap {{ max-width: 1080px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px; color: #00e5b0; font-size: 24px; }}
  .meta {{ color: #7a95b5; font-size: 13px; margin-bottom: 20px; }}
  .grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 22px; }}
  .kpi {{ background: #121a29; border: 1px solid #22324a; border-radius: 8px; padding: 14px; }}
  .kpi .v {{ font-family: Consolas, monospace; font-size: 22px; font-weight: 700; color: #00e5b0; }}
  .kpi .l {{ font-size: 11px; color: #7a95b5; text-transform: uppercase; margin-top: 4px; }}
  h2 {{ font-size: 15px; color: #2596ff; margin: 22px 0 8px; text-transform: uppercase; letter-spacing: .5px; }}
  table {{ width: 100%; border-collapse: collapse; background: #121a29; border: 1px solid #22324a; border-radius: 8px; overflow: hidden; }}
  th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid #1b283d; font-size: 13px; }}
  th {{ background: #162033; color: #7a95b5; font-size: 11px; text-transform: uppercase; }}
  small {{ color: #7a95b5; font-size: 11px; }}
  .bar {{ display: inline-block; width: 90px; height: 8px; background: #1a2639; border-radius: 99px; overflow: hidden; vertical-align: middle; margin-right: 6px; }}
  .bar > span {{ display: block; height: 100%; background: #00e5b0; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>TelegramBackup {esc(str(report.get('version', VERSION)))} — Audit Report</h1>
  <div class="meta">Generated: {esc(str(report.get('generated_at', '')))} &bull; Machine ID: <code>{esc(str(report.get('machine_id', '')))}</code> &bull; Health: <strong>{esc(str(report.get('health', 'Healthy')))}</strong> &bull; Destinations: {esc(', '.join(report.get('destinations_active', [])) or 'None')}</div>
  <div class="grid">
    <div class="kpi"><div class="v">{int(s.get('all_time_uploaded', 0)):,}</div><div class="l">All-Time Uploaded</div></div>
    <div class="kpi"><div class="v">{esc(format_bytes(s.get('all_time_bytes', 0)))}</div><div class="l">Total Data Backed Up</div></div>
    <div class="kpi"><div class="v">{float(s.get('success_rate_pct', 100.0)):.1f}%</div><div class="l">Success Rate</div></div>
    <div class="kpi"><div class="v">{int(s.get('today_uploaded', 0)):,}</div><div class="l">Uploaded Today ({esc(format_bytes(s.get('today_bytes', 0)))})</div></div>
  </div>
  <h2>Watched Folders</h2>
  <table><thead><tr><th>Folder</th><th>Status</th><th>Route</th><th>Files</th><th>Coverage</th></tr></thead><tbody>{folder_rows}</tbody></table>
  <h2>Recent Transfers ({len(recent):,})</h2>
  <table><thead><tr><th>Timestamp</th><th>File</th><th>Size</th><th>Destination</th><th>Category</th></tr></thead><tbody>{recent_rows}</tbody></table>
</div>
</body>
</html>
"""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(doc)
    return len(recent)


def format_bytes(value):
    value = float(value or 0)
    if value >= 1024 ** 3:
        return f"{value / 1024 ** 3:.2f} GB"
    if value >= 1024 ** 2:
        return f"{value / 1024 ** 2:.2f} MB"
    if value >= 1024:
        return f"{value / 1024:.1f} KB"
    return f"{int(value)} B"


def format_limit(value):
    value = int(value or 0)
    if not value:
        return "Unlimited"
    if value % (1024 * 1024) == 0:
        return f"{value // (1024 * 1024)} MB/s"
    return f"{value // 1024} KB/s"


def parse_limit(value):
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value or "").strip().lower().replace("/s", "")
    if not text or text in {"unlimited", "off", "none", "0"}:
        return 0
    try:
        if text.endswith("mb"):
            return max(0, int(float(text[:-2].strip()) * 1024 * 1024))
        if text.endswith("kb"):
            return max(0, int(float(text[:-2].strip()) * 1024))
        return max(0, int(float(text))) * 1024
    except (TypeError, ValueError):
        return 0


def parse_data_quota(value) -> int:
    """Parse a daily data quota specification into integer megabytes (0 = Off)."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(round(value)))
    text = str(value or "").strip().lower()
    if not text or text in {"off", "unlimited", "none", "0", "0 mb", "0 gb"}:
        return 0
    try:
        if text.endswith("tb"):
            return max(0, int(round(float(text[:-2].strip()) * 1024 * 1024)))
        if text.endswith("gb"):
            return max(0, int(round(float(text[:-2].strip()) * 1024)))
        if text.endswith("mb"):
            return max(0, int(round(float(text[:-2].strip()))))
        if text.endswith("kb"):
            return max(0, int(round(float(text[:-2].strip()) / 1024.0)))
        return max(0, int(round(float(text))))
    except (TypeError, ValueError):
        return 0


def format_data_quota(quota_mb: int | str | None) -> str:
    """Format a daily upload quota (MB) for display."""
    mb = parse_data_quota(quota_mb)
    if mb <= 0:
        return "Off"
    if mb >= 1024:
        gb = mb / 1024.0
        if abs(gb - round(gb)) < 1e-6:
            return f"{int(round(gb))} GB"
        return f"{gb:.1f} GB"
    return f"{mb} MB"


def evaluate_daily_quota(
    today_bytes: int,
    quota_mb: int | str | None,
    overridden_date: str | None = None,
    today: date | None = None,
) -> dict:
    """Evaluate daily upload quota consumption, remaining allowance, and pause state."""
    mb = parse_data_quota(quota_mb)
    used = max(0, int(today_bytes or 0))
    quota_bytes = mb * 1024 * 1024
    today_iso = (today or date.today()).isoformat()
    overridden = bool(overridden_date and str(overridden_date) == today_iso)
    if mb <= 0 or quota_bytes <= 0:
        return {
            "enabled": False,
            "quota_mb": 0,
            "quota_bytes": 0,
            "used_bytes": used,
            "remaining_bytes": 0,
            "pct": 0.0,
            "reached": False,
            "overridden": False,
            "paused": False,
        }
    reached = used >= quota_bytes
    pct = min(1.0, used / max(1, quota_bytes))
    return {
        "enabled": True,
        "quota_mb": mb,
        "quota_bytes": quota_bytes,
        "used_bytes": used,
        "remaining_bytes": max(0, quota_bytes - used),
        "pct": pct,
        "reached": reached,
        "overridden": overridden,
        "paused": bool(reached and not overridden),
    }


def create_folder_archive(
    folder: str,
    output_zip: str,
    file_filter: FileFilter | None = None,
    recursive: bool = True,
    stop_event: threading.Event | None = None,
    folder_ignore_patterns: dict | None = None,
) -> dict:
    """Pack eligible files from ``folder`` into ``output_zip`` respecting ``file_filter`` pruning."""
    src_root = os.path.abspath(folder or "")
    out_abs = os.path.abspath(output_zip or "")
    if not src_root or not os.path.isdir(src_root):
        raise FileNotFoundError(f"Folder not found: {folder}")

    base_ff = file_filter or FileFilter(exts=[], smart_ignore=True)
    ff = resolve_folder_filter(src_root, base_ff, folder_ignore_patterns)
    skip_dir = lambda d: not ff.should_descend(d)
    root_name = os.path.basename(src_root.rstrip("\\/")) or "backup"

    parent = os.path.dirname(out_abs)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_zip = f"{out_abs}.tmp.{os.getpid()}.{threading.get_ident()}"

    files_added = 0
    filtered_files = 0
    raw_bytes = 0
    cancelled = False

    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for fpath in iter_files_scandir(src_root, recursive=recursive, stop_event=stop_event, skip_dir_cb=skip_dir):
                if stop_event and stop_event.is_set():
                    cancelled = True
                    break
                if os.path.abspath(fpath) == out_abs or os.path.abspath(fpath) == tmp_zip:
                    continue
                ok, _reason = ff.should_include_file(fpath)
                if not ok:
                    filtered_files += 1
                    continue
                try:
                    sz = os.path.getsize(fpath)
                except OSError:
                    continue
                rel = os.path.relpath(fpath, src_root)
                arcname = os.path.join(root_name, rel).replace("\\", "/")
                try:
                    zf.write(fpath, arcname=arcname)
                    files_added += 1
                    raw_bytes += sz
                except OSError:
                    continue

        if cancelled or files_added == 0:
            try:
                if os.path.exists(tmp_zip):
                    os.unlink(tmp_zip)
            except OSError:
                pass
            return {
                "zip_path": "",
                "folder": src_root,
                "files_added": 0 if cancelled else files_added,
                "filtered_files": filtered_files,
                "raw_bytes": raw_bytes,
                "zip_bytes": 0,
                "oversized_tg": False,
                "cancelled": cancelled,
            }

        os.replace(tmp_zip, out_abs)
        zip_bytes = os.path.getsize(out_abs)
        return {
            "zip_path": out_abs,
            "folder": src_root,
            "files_added": files_added,
            "filtered_files": filtered_files,
            "raw_bytes": raw_bytes,
            "zip_bytes": zip_bytes,
            "oversized_tg": zip_bytes > MAX_SIZE,
            "cancelled": False,
        }
    finally:
        if os.path.exists(tmp_zip):
            try:
                os.unlink(tmp_zip)
            except OSError:
                pass


def cleanup_stale_archives(staging_dir: str, max_age_hours: float = 24.0) -> int:
    """Remove leftover staged backup ZIP files older than ``max_age_hours``."""
    if not staging_dir or not os.path.isdir(staging_dir):
        return 0
    cutoff = time.time() - max(0.0, float(max_age_hours)) * 3600.0
    removed = 0
    try:
        with os.scandir(staging_dir) as it:
            for entry in it:
                if not entry.is_file() or not entry.name.lower().endswith(".zip"):
                    continue
                try:
                    if entry.stat().st_mtime <= cutoff:
                        os.unlink(entry.path)
                        removed += 1
                except OSError:
                    continue
    except OSError:
        pass
    return removed


def clamp_split_chunk_mb(value, default: int = 45) -> int:
    """Parse and clamp Telegram split chunk size (MB) to a safe [5, 49] range."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return max(5, min(49, int(round(value))))
    text = str(value or "").strip().lower()
    if text.endswith("mb"):
        text = text[:-2].strip()
    try:
        num = int(round(float(text)))
    except (TypeError, ValueError):
        return default
    return max(5, min(49, num))


def cleanup_split_parts(parts: list[str] | tuple[str, ...]) -> int:
    """Delete temporary staged split-part files safely."""
    removed = 0
    for p in (parts or ()):
        try:
            if p and os.path.isfile(p):
                os.unlink(p)
                removed += 1
        except OSError:
            pass
    return removed


def cleanup_stale_splits(staging_dir: str, max_age_hours: float = 24.0) -> int:
    """Remove leftover staged ``.partNNN`` files older than ``max_age_hours``."""
    if not staging_dir or not os.path.isdir(staging_dir):
        return 0
    cutoff = time.time() - max(0.0, float(max_age_hours)) * 3600.0
    removed = 0
    try:
        with os.scandir(staging_dir) as it:
            for entry in it:
                if not entry.is_file() or not re.search(r"\.part\d{3,}$", entry.name, re.IGNORECASE):
                    continue
                try:
                    if entry.stat().st_mtime <= cutoff:
                        os.unlink(entry.path)
                        removed += 1
                except OSError:
                    continue
    except OSError:
        pass
    return removed


def split_file_into_chunks(
    src_path: str,
    staging_dir: str,
    chunk_mb: int = 45,
    stop_event: threading.Event | None = None,
    chunk_bytes_override: int | None = None,
) -> dict:
    """Split ``src_path`` into numbered ``.part001``..``.partNNN`` chunks off the UI thread."""
    if not src_path or not os.path.isfile(src_path):
        raise FileNotFoundError(f"Source file not found: {src_path}")
    total_size = os.path.getsize(src_path)
    if total_size <= 0:
        raise ValueError("Cannot split an empty file.")
    mb = clamp_split_chunk_mb(chunk_mb)
    chunk_bytes = max(1, int(chunk_bytes_override)) if chunk_bytes_override else (mb * 1024 * 1024)
    os.makedirs(staging_dir, exist_ok=True)

    base = os.path.basename(src_path)
    token = f"{os.getpid()}_{threading.get_ident()}_{int(time.time() * 1000)}"
    parts: list[str] = []
    md5 = hashlib.md5()
    cancelled = False
    read_buf = 1024 * 1024

    try:
        with open(src_path, "rb") as src:
            part_idx = 1
            while True:
                if stop_event and stop_event.is_set():
                    cancelled = True
                    break
                part_path = os.path.join(staging_dir, f"{base}.{token}.part{part_idx:03d}")
                written = 0
                with open(part_path, "wb") as dst:
                    while written < chunk_bytes:
                        if stop_event and stop_event.is_set():
                            cancelled = True
                            break
                        to_read = min(read_buf, chunk_bytes - written)
                        buf = src.read(to_read)
                        if not buf:
                            break
                        md5.update(buf)
                        dst.write(buf)
                        written += len(buf)
                if cancelled or written == 0:
                    try:
                        if os.path.exists(part_path):
                            os.unlink(part_path)
                    except OSError:
                        pass
                    break
                parts.append(part_path)
                if written < chunk_bytes:
                    break
                part_idx += 1
        if cancelled:
            cleanup_split_parts(parts)
            return {
                "parts": [],
                "part_count": 0,
                "chunk_bytes": chunk_bytes,
                "total_bytes": total_size,
                "orig_md5": "",
                "cancelled": True,
            }
        clean_parts: list[str] = []
        for idx, p in enumerate(parts, start=1):
            final_p = os.path.join(staging_dir, f"{base}.part{idx:03d}")
            if os.path.exists(final_p):
                final_p = p
            else:
                try:
                    os.replace(p, final_p)
                except OSError:
                    final_p = p
            clean_parts.append(final_p)
        return {
            "parts": clean_parts,
            "part_count": len(clean_parts),
            "chunk_bytes": chunk_bytes,
            "total_bytes": total_size,
            "orig_md5": md5.hexdigest(),
            "cancelled": False,
        }
    except Exception:
        cleanup_split_parts(parts)
        raise


def discover_split_parts(first_part_path: str) -> list[str]:
    """Given any ``<name>.part001`` file, discover contiguous ``.part001..N`` siblings."""
    if not first_part_path:
        return []
    abs_p = os.path.abspath(first_part_path)
    m = re.match(r"^(.*)\.part(\d{3,})$", abs_p, re.IGNORECASE)
    if not m:
        return [abs_p] if os.path.isfile(abs_p) else []
    prefix = m.group(1)
    width = len(m.group(2))
    found = []
    idx = 1
    while True:
        cand = f"{prefix}.part{idx:0{width}d}"
        if not os.path.isfile(cand):
            break
        found.append(cand)
        idx += 1
    return found


def reassemble_split_parts(
    first_part_or_paths,
    output_path: str,
    stop_event: threading.Event | None = None,
) -> dict:
    """Reassemble ``.part001``..``.partNNN`` files atomically into ``output_path``."""
    if isinstance(first_part_or_paths, (str, Path)):
        parts = discover_split_parts(str(first_part_or_paths))
    else:
        parts = [os.path.abspath(str(p)) for p in (first_part_or_paths or []) if p]
    if not parts:
        raise FileNotFoundError("No split .part files found to reassemble.")
    for p in parts:
        if not os.path.isfile(p):
            raise FileNotFoundError(f"Missing split part: {os.path.basename(p)}")

    out_abs = os.path.abspath(output_path or "")
    if not out_abs:
        raise ValueError("Output file path is required.")
    parent = os.path.dirname(out_abs)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_out = f"{out_abs}.tmp.{os.getpid()}.{threading.get_ident()}"
    md5 = hashlib.md5()
    total_bytes = 0
    cancelled = False
    read_buf = 1024 * 1024

    try:
        with open(tmp_out, "wb") as dst:
            for p in parts:
                if stop_event and stop_event.is_set():
                    cancelled = True
                    break
                with open(p, "rb") as src:
                    while True:
                        if stop_event and stop_event.is_set():
                            cancelled = True
                            break
                        buf = src.read(read_buf)
                        if not buf:
                            break
                        md5.update(buf)
                        dst.write(buf)
                        total_bytes += len(buf)
                if cancelled:
                    break
        if cancelled:
            try:
                if os.path.exists(tmp_out):
                    os.unlink(tmp_out)
            except OSError:
                pass
            return {
                "output_path": "",
                "parts_used": len(parts),
                "total_bytes": 0,
                "md5": "",
                "cancelled": True,
            }
        os.replace(tmp_out, out_abs)
        return {
            "output_path": out_abs,
            "parts_used": len(parts),
            "total_bytes": total_bytes,
            "md5": md5.hexdigest(),
            "cancelled": False,
        }
    finally:
        if os.path.exists(tmp_out):
            try:
                os.unlink(tmp_out)
            except OSError:
                pass


def parse_snooze_minutes(value) -> int:
    """Parse a snooze duration (e.g. 15, '30m', '1 hour', '2h') into integer minutes."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(round(value)))
    text = str(value or "").strip().lower()
    if not text or text in {"off", "none", "0", "cancel"}:
        return 0
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours|m|min|mins|minute|minutes)?$", text)
    if not m:
        return 0
    num = float(m.group(1))
    unit = m.group(2) or "m"
    if unit.startswith("h"):
        return max(0, int(round(num * 60)))
    return max(0, int(round(num)))


def format_snooze_remaining(seconds_left: float) -> str:
    """Format remaining snooze duration as a compact human-readable countdown."""
    secs = max(0, int(round(float(seconds_left or 0.0))))
    if secs <= 0:
        return "0s"
    hours, rem = divmod(secs, 3600)
    mins, sec = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    if mins > 0:
        return f"{mins}m {sec:02d}s"
    return f"{sec}s"


def evaluate_snooze_state(snooze_until_ts: float | None, now_ts: float | None = None) -> dict:
    """Evaluate active snooze countdown and whether a snooze window just expired."""
    if snooze_until_ts is None:
        return {
            "active": False,
            "remaining_seconds": 0.0,
            "remaining_label": "0s",
            "expired": False,
        }
    now = time.time() if now_ts is None else float(now_ts)
    rem = float(snooze_until_ts) - now
    if rem <= 0:
        return {
            "active": False,
            "remaining_seconds": 0.0,
            "remaining_label": "0s",
            "expired": True,
        }
    return {
        "active": True,
        "remaining_seconds": rem,
        "remaining_label": format_snooze_remaining(rem),
        "expired": False,
    }


def safe_int(value, default, minimum=None):
    try:
        result = int(float(str(value).strip()))
    except (TypeError, ValueError):
        result = default
    return max(minimum, result) if minimum is not None else result


def safe_float(value, default, minimum=None, maximum=None):
    try:
        result = float(str(value).strip())
    except (TypeError, ValueError):
        result = default
    if minimum is not None:
        result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    return result


def network_available():
    """Lightweight reachability check used only at the configured interval."""
    try:
        with socket.create_connection(("api.telegram.org", 443), timeout=3):
            return True
    except OSError:
        try:
            with socket.create_connection(("www.googleapis.com", 443), timeout=3):
                return True
        except OSError:
            return False


# ── Stats Manager ─────────────────────────────────────────────────────────────


class StatsManager:
    """Small, rate-limited atomic JSON store for daily, session, and all-time stats."""

    HISTORY_DAYS_LIMIT = 30
    RECENT_TRANSFERS_LIMIT = 200

    def __init__(self, path=STATS_FILE):
        self.path = path
        self.lock = threading.Lock()
        self.last_write = 0.0
        self.data = {
            "date": date.today().isoformat(),
            "today": {},
            "all_time": {},
            "daily_history": {},
            "by_category": {},
            "by_destination": {},
            "recent_transfers": [],
        }
        try:
            with open(path, encoding="utf-8") as handle:
                loaded = json.load(handle)
                if isinstance(loaded, dict):
                    self.data.update(loaded)
        except (OSError, ValueError, TypeError):
            pass
        if not isinstance(self.data.get("daily_history"), dict):
            self.data["daily_history"] = {}
        if not isinstance(self.data.get("by_category"), dict):
            self.data["by_category"] = {}
        if not isinstance(self.data.get("by_destination"), dict):
            self.data["by_destination"] = {}
        if not isinstance(self.data.get("recent_transfers"), list):
            self.data["recent_transfers"] = []
        if self.data.get("date") != date.today().isoformat():
            prev_date = self.data.get("date")
            prev_today = self.data.get("today")
            if prev_date and isinstance(prev_today, dict) and prev_today:
                self.data["daily_history"].setdefault(prev_date, prev_today)
            self.data["date"] = date.today().isoformat()
            self.data["today"] = {}
        self.session = {
            "start_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "uploaded": 0,
            "bytes": 0,
            "errors": 0,
            "skipped": 0,
            "by_destination": {},
        }

    def _sync_daily_history_locked(self):
        today_iso = self.data.get("date") or date.today().isoformat()
        dh = self.data.setdefault("daily_history", {})
        today_bucket = self.data.get("today", {})
        dh[today_iso] = {
            "uploaded": int(today_bucket.get("uploaded", 0) or 0),
            "bytes": int(today_bucket.get("bytes", 0) or 0),
            "errors": int(today_bucket.get("errors", 0) or 0),
            "skipped": int(today_bucket.get("skipped", 0) or 0),
        }
        if len(dh) > self.HISTORY_DAYS_LIMIT:
            for old_key in sorted(dh.keys())[:-self.HISTORY_DAYS_LIMIT]:
                dh.pop(old_key, None)

    def record_upload(self, size=0, filename: str | None = None, destination: str | None = None, file_path: str | None = None):
        with self.lock:
            self._rollover_day_locked()
            sz = int(size or 0)
            for bucket in (self.data.setdefault("today", {}), self.data.setdefault("all_time", {})):
                bucket["uploaded"] = bucket.get("uploaded", 0) + 1
                bucket["bytes"] = bucket.get("bytes", 0) + sz
            if filename:
                cat = classify_file_category(filename)
                cats = self.data.setdefault("by_category", {})
                cb = cats.setdefault(cat, {"uploaded": 0, "bytes": 0})
                cb["uploaded"] = int(cb.get("uploaded", 0) or 0) + 1
                cb["bytes"] = int(cb.get("bytes", 0) or 0) + sz
            dest_name = str(destination or "").strip()
            if dest_name:
                dests = self.data.setdefault("by_destination", {})
                db = dests.setdefault(dest_name, {"uploaded": 0, "bytes": 0, "errors": 0})
                db["uploaded"] = int(db.get("uploaded", 0) or 0) + 1
                db["bytes"] = int(db.get("bytes", 0) or 0) + sz
                s_dests = self.session.setdefault("by_destination", {})
                sb = s_dests.setdefault(dest_name, {"uploaded": 0, "bytes": 0, "errors": 0})
                sb["uploaded"] = int(sb.get("uploaded", 0) or 0) + 1
                sb["bytes"] = int(sb.get("bytes", 0) or 0) + sz
            if filename or file_path:
                raw_target = str(file_path or filename or "")
                disp_name = os.path.basename(raw_target) or raw_target
                rt = self.data.setdefault("recent_transfers", [])
                rt.append({
                    "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "name": disp_name,
                    "path": raw_target,
                    "size": sz,
                    "destination": dest_name or "Telegram",
                    "category": classify_file_category(disp_name),
                })
                if len(rt) > self.RECENT_TRANSFERS_LIMIT:
                    del rt[:-self.RECENT_TRANSFERS_LIMIT]
            self._sync_daily_history_locked()
            self.session["uploaded"] += 1
            self.session["bytes"] += sz
            self._flush_locked()

    def record_error(self, destination: str | None = None):
        with self.lock:
            self._rollover_day_locked()
            for bucket in (self.data.setdefault("today", {}), self.data.setdefault("all_time", {})):
                bucket["errors"] = bucket.get("errors", 0) + 1
            dest_name = str(destination or "").strip()
            if dest_name:
                dests = self.data.setdefault("by_destination", {})
                db = dests.setdefault(dest_name, {"uploaded": 0, "bytes": 0, "errors": 0})
                db["errors"] = int(db.get("errors", 0) or 0) + 1
                s_dests = self.session.setdefault("by_destination", {})
                sb = s_dests.setdefault(dest_name, {"uploaded": 0, "bytes": 0, "errors": 0})
                sb["errors"] = int(sb.get("errors", 0) or 0) + 1
            self._sync_daily_history_locked()
            self.session["errors"] += 1
            self._flush_locked()

    def record_destination_error(self, destination: str):
        """Record a per-destination error without double-counting global totals."""
        dest_name = str(destination or "").strip()
        if not dest_name:
            return
        with self.lock:
            dests = self.data.setdefault("by_destination", {})
            db = dests.setdefault(dest_name, {"uploaded": 0, "bytes": 0, "errors": 0})
            db["errors"] = int(db.get("errors", 0) or 0) + 1
            s_dests = self.session.setdefault("by_destination", {})
            sb = s_dests.setdefault(dest_name, {"uploaded": 0, "bytes": 0, "errors": 0})
            sb["errors"] = int(sb.get("errors", 0) or 0) + 1
            self._flush_locked()

    def record_skip(self):
        with self.lock:
            self._rollover_day_locked()
            for bucket in (self.data.setdefault("today", {}), self.data.setdefault("all_time", {})):
                bucket["skipped"] = bucket.get("skipped", 0) + 1
            self._sync_daily_history_locked()
            self.session["skipped"] += 1
            self._flush_locked()

    def _rollover_day_locked(self):
        today_iso = date.today().isoformat()
        if self.data.get("date") != today_iso:
            prev_date = self.data.get("date")
            prev_today = self.data.get("today")
            if prev_date and isinstance(prev_today, dict) and prev_today:
                self.data.setdefault("daily_history", {}).setdefault(prev_date, dict(prev_today))
            self.data["date"] = today_iso
            self.data["today"] = {}

    def daily_series(self, days: int = 7, today: date | None = None) -> list[dict]:
        """Return ordered daily stats for the last ``days`` days (oldest -> newest)."""
        days = max(1, min(30, int(days or 7)))
        end_day = today or date.today()
        with self.lock:
            dh = self.data.get("daily_history", {})
            today_iso = self.data.get("date")
            today_bucket = self.data.get("today", {})
            series = []
            for offset in range(days - 1, -1, -1):
                d = end_day - timedelta(days=offset)
                iso = d.isoformat()
                bucket = dh.get(iso)
                if bucket is None and iso == today_iso:
                    bucket = today_bucket
                bucket = bucket if isinstance(bucket, dict) else {}
                series.append({
                    "date": iso,
                    "label": d.strftime("%a") if days <= 7 else d.strftime("%m-%d"),
                    "uploaded": int(bucket.get("uploaded", 0) or 0),
                    "bytes": int(bucket.get("bytes", 0) or 0),
                    "errors": int(bucket.get("errors", 0) or 0),
                    "skipped": int(bucket.get("skipped", 0) or 0),
                })
            return series

    def category_breakdown(self) -> list[dict]:
        """Return category upload stats sorted by bytes descending."""
        with self.lock:
            cats = self.data.get("by_category", {})
            rows = []
            total_bytes = sum(int(v.get("bytes", 0) or 0) for v in cats.values() if isinstance(v, dict))
            total_count = sum(int(v.get("uploaded", 0) or 0) for v in cats.values() if isinstance(v, dict))
            for cat, info in cats.items():
                if not isinstance(info, dict):
                    continue
                cnt = int(info.get("uploaded", 0) or 0)
                b_val = int(info.get("bytes", 0) or 0)
                if cnt <= 0 and b_val <= 0:
                    continue
                share = (b_val / total_bytes) if total_bytes > 0 else (cnt / max(1, total_count))
                rows.append({
                    "category": str(cat),
                    "uploaded": cnt,
                    "bytes": b_val,
                    "share": max(0.0, min(1.0, share)),
                })
            rows.sort(key=lambda r: (r["bytes"], r["uploaded"]), reverse=True)
            return rows

    def destination_breakdown(self) -> list[dict]:
        """Return per-destination upload stats sorted by bytes then uploaded count."""
        with self.lock:
            dests = self.data.get("by_destination", {})
            rows = []
            total_bytes = sum(int(v.get("bytes", 0) or 0) for v in dests.values() if isinstance(v, dict))
            total_count = sum(int(v.get("uploaded", 0) or 0) for v in dests.values() if isinstance(v, dict))
            for dest, info in dests.items():
                if not isinstance(info, dict):
                    continue
                cnt = int(info.get("uploaded", 0) or 0)
                b_val = int(info.get("bytes", 0) or 0)
                errs = int(info.get("errors", 0) or 0)
                if cnt <= 0 and b_val <= 0 and errs <= 0:
                    continue
                share = (b_val / total_bytes) if total_bytes > 0 else (cnt / max(1, total_count))
                rows.append({
                    "destination": str(dest),
                    "uploaded": cnt,
                    "bytes": b_val,
                    "errors": errs,
                    "share": max(0.0, min(1.0, share)),
                })
            rows.sort(key=lambda r: (r["bytes"], r["uploaded"], r["destination"]), reverse=True)
            return rows

    def flush(self):
        with self.lock:
            self._flush_locked(force=True)

    def _flush_locked(self, force=False):
        now = time.monotonic()
        if not force and now - self.last_write < 5:
            return
        self.last_write = now
        try:
            atomic_write_json(self.path, self.data, indent=2)
        except OSError:
            pass

    def recent_transfers_list(self, limit: int = 200) -> list[dict]:
        """Return persisted recent completed transfers ordered newest-first."""
        lim = max(1, int(limit or 200))
        with self.lock:
            rt = self.data.get("recent_transfers", [])
            if not isinstance(rt, list):
                return []
            return [dict(r) for r in reversed(rt) if isinstance(r, dict)][:lim]

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps({"data": self.data, "session": self.session}))


# ── Telegram Uploader (persistent HTTPX pool + streaming progress + atomic hist)


class Uploader(threading.Thread):
    def __init__(self, token, chat_id, cbs, limiter=None, cancel_event=None, history_path=HISTORY_FILE,
                 caption_template: str = "", priority_mode: str = "fifo",
                 split_large_files: bool = False, split_chunk_mb: int = 45,
                 split_staging_dir: str | None = None,
                 thread_id: int | str | None = None,
                 folder_threads: dict | None = None,
                 min_free_disk_mb: int = 0):
        super().__init__(daemon=True)
        self.token, self.chat_id = token, chat_id
        self.on_log = cbs["log"]
        self.on_stat = cbs["stat"]
        self.on_count = cbs["count"]
        self.on_skip = cbs["skip"]
        self.on_speed = cbs["speed"]
        self.on_item = cbs.get("item", lambda *args, **kwargs: None)
        self.is_online = cbs.get("is_online", lambda: True)
        self.is_cancelled = cbs.get("is_cancelled", lambda path: False)
        self.limiter = limiter or BandwidthLimiter()
        self.cancel_event = cancel_event or threading.Event()
        self.caption_template = str(caption_template or "")
        self.split_large_files = bool(split_large_files)
        self.split_chunk_mb = clamp_split_chunk_mb(split_chunk_mb)
        self.split_staging_dir = split_staging_dir or os.path.join(tempfile.gettempdir(), "TelegramBackup_Splits")
        self.thread_id = parse_telegram_thread_id(thread_id)
        self.folder_threads = dict(folder_threads) if isinstance(folder_threads, dict) else {}
        self.min_free_disk_mb = parse_min_free_disk_mb(min_free_disk_mb, default=0)
        self.q = PriorityPathQueue(mode=priority_mode)
        self.history = HistoryStore(history_path, debounce_seconds=45.0)
        self.uploaded = self.history._items  # backward-compatible attribute
        self.active = True
        self.DELAY = 1.5
        self.MAX_RETRIES = 5

    def _emit_item(self, path, destination, status, progress=0.0, retries=0, detail=""):
        try:
            self.on_item(path, destination, status, progress, retries, detail)
        except TypeError:
            self.on_item(path, destination, status, progress, retries)

    def set_priority_mode(self, mode: str) -> str:
        return self.q.set_mode(mode)

    def promote(self, path: str) -> bool:
        return self.q.promote(path)

    def enqueue(self, path, priority: bool = False):
        detail = "Prioritized for Telegram" if priority else "Queued for Telegram"
        self._emit_item(path, "Telegram", "Waiting", 0.0, 0, detail)
        self.q.put(path, priority=priority)

    def stop(self):
        self.active = False
        self.cancel_event.set()
        self.history.flush(force=True)

    def run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._loop())
        finally:
            self.history.flush(force=True)
            loop.close()

    def _build_request(self):
        kwargs = {
            "connection_pool_size": 8,
            "pool_timeout": 30.0,
            "connect_timeout": 30.0,
            "read_timeout": 120.0,
            "write_timeout": 120.0,
        }
        try:
            return HTTPXRequest(media_write_timeout=120.0, **kwargs)
        except TypeError:
            return HTTPXRequest(**kwargs)

    async def _send_document_with_retry(
        self,
        bot,
        file_path: str,
        queue_path: str,
        caption: str,
        upload_name: str,
        file_size: int,
        progress_offset: float = 0.0,
        progress_span: float = 1.0,
        status_prefix: str = "Telegram",
        message_thread_id: int | None = None,
    ) -> tuple[bool, int, str]:
        """Upload one local file (or split part) with shared bandwidth & flood-wait retries."""
        last_error = ""
        for attempt in range(1, self.MAX_RETRIES + 1):
            if not self.active:
                return False, attempt, last_error or "Stopped"
            try:
                t0 = time.monotonic()
                with open(file_path, "rb") as doc:
                    throttled = ThrottledReader(
                        doc,
                        self.limiter,
                        self.cancel_event,
                        total_size=file_size,
                        progress_cb=lambda pct, qp=queue_path, a=attempt, off=progress_offset, span=progress_span, sp=status_prefix, un=upload_name: (
                            self._emit_item(qp, "Telegram", "Uploading", min(1.0, off + pct * span), a - 1, f"Uploading ({min(1.0, off + pct * span) * 100:.0f}%)"),
                            self.on_stat(f"{sp} {pct * 100:.0f}%: {un}"),
                        ),
                        speed_cb=self.on_speed,
                    )
                    upload_file = InputFile(
                        throttled,
                        filename=upload_name,
                        read_file_handle=False,
                    )
                    self._emit_item(queue_path, "Telegram", "Uploading", progress_offset, attempt - 1, f"Attempt {attempt}/{self.MAX_RETRIES}")
                    send_kwargs = {
                        "chat_id": self.chat_id,
                        "document": upload_file,
                        "caption": caption,
                        "parse_mode": "HTML",
                        "read_timeout": 120,
                        "write_timeout": 120,
                        "connect_timeout": 30,
                    }
                    if message_thread_id is not None and int(message_thread_id) > 0:
                        send_kwargs["message_thread_id"] = int(message_thread_id)
                    await bot.send_document(**send_kwargs)
                if throttled.cancelled or self.cancel_event.is_set():
                    raise RuntimeError("Upload cancelled")
                elapsed = max(time.monotonic() - t0, 0.1)
                self.on_speed(file_size / elapsed)
                return True, attempt, ""
            except TelegramError as e:
                msg = str(e)
                last_error = msg
                retry_after = None
                if hasattr(e, "retry_after") and e.retry_after:
                    retry_after = int(e.retry_after) + 2
                else:
                    m = re.search(r"retry[^\d]*(\d+)", msg, re.IGNORECASE)
                    if m:
                        retry_after = int(m.group(1)) + 2
                if retry_after:
                    self.on_log(
                        f"⏳  Flood control — waiting {retry_after}s before retry "
                        f"(attempt {attempt}/{self.MAX_RETRIES})  [{upload_name}]",
                        "warn",
                    )
                    self._emit_item(queue_path, "Telegram", "Retrying", progress_offset, attempt, f"Telegram flood wait {retry_after}s")
                    self.on_stat(f"⏳ Flood wait {retry_after}s…")
                    waited = 0
                    while waited < retry_after and self.active:
                        chunk = min(5, retry_after - waited)
                        await asyncio.sleep(chunk)
                        waited += chunk
                        remaining = retry_after - waited
                        if remaining > 0:
                            self.on_stat(f"⏳ Resuming in {remaining}s…")
                    continue
                self.on_log(f"❌  Telegram: {e}  (attempt {attempt}/{self.MAX_RETRIES})", "err")
                if attempt < self.MAX_RETRIES:
                    backoff = 2 ** attempt
                    self.on_log(f"   Retrying in {backoff}s…", "sub")
                    self._emit_item(queue_path, "Telegram", "Retrying", progress_offset, attempt, f"Retry {attempt}/{self.MAX_RETRIES}: {msg}")
                    await asyncio.sleep(backoff)
                continue
            except Exception as e:
                last_error = str(e)
                if not self.active or self.cancel_event.is_set():
                    break
                self.on_log(f"❌  {e}", "err")
                self._emit_item(
                    queue_path,
                    "Telegram",
                    "Retrying" if attempt < self.MAX_RETRIES else "Error",
                    progress_offset,
                    attempt,
                    last_error,
                )
                if attempt < self.MAX_RETRIES:
                    await asyncio.sleep(2 ** attempt)
                continue
        return False, self.MAX_RETRIES, last_error or "Telegram upload failed"

    async def _loop(self):
        request = self._build_request()
        async with Bot(token=self.token, request=request) as bot:
            while self.active:
                try:
                    path = self.q.get(timeout=1.5)
                except queue.Empty:
                    self.history.flush(force=False)
                    continue
                if self.is_cancelled(path):
                    self._emit_item(path, "Telegram", "Removed", 0.0, 0, "Removed from queue")
                    continue
                if not os.path.exists(path):
                    self.on_log(f"⚠  Gone: {os.path.basename(path)}", "warn")
                    self._emit_item(path, "Telegram", "Error", 0.0, 0, "Source file no longer exists")
                    self.on_skip("error")
                    continue
                try:
                    sz = os.path.getsize(path)
                except OSError as exc:
                    self.on_log(f"⚠  Unreadable: {os.path.basename(path)}", "warn")
                    self._emit_item(path, "Telegram", "Error", 0.0, 0, f"Unreadable: {exc}")
                    self.on_skip("error")
                    continue
                needs_split = sz > MAX_SIZE
                if needs_split and not self.split_large_files:
                    self.on_log(f"⛔  >50MB: {os.path.basename(path)}", "warn")
                    self._emit_item(path, "Telegram", "Skipped", 0.0, 0, "Exceeds 50 MB Telegram Bot API limit")
                    self.on_skip("size")
                    continue
                if sz == 0:
                    self.on_log(f"⚠  Empty: {os.path.basename(path)}", "warn")
                    self._emit_item(path, "Telegram", "Error", 0.0, 0, "Empty file (0 B)")
                    self.on_skip("error")
                    continue
                try:
                    key = f"{path}::{fhash(path)}"
                except OSError as exc:
                    self.on_log(f"❌  Read error: {os.path.basename(path)} — {exc}", "err")
                    self._emit_item(path, "Telegram", "Error", 0.0, 0, f"Hash read error: {exc}")
                    self.on_skip("error")
                    continue
                if key in self.history:
                    self.on_log(f"⏭  Duplicate: {os.path.basename(path)}", "sub")
                    self._emit_item(path, "Telegram", "Duplicate", 1.0, 0, "Already backed up to Telegram")
                    self.on_skip("dup")
                    continue

                self._emit_item(path, "Telegram", "Waiting", 0.0, 0, "Preparing Telegram upload")
                while self.active and not self.is_online():
                    self._emit_item(path, "Telegram", "Paused", 0.0, 0, "Waiting for internet connection")
                    self.on_stat("Offline — waiting for internet connection")
                    await asyncio.sleep(5)
                if not self.active:
                    break

                base_cap = build_telegram_caption(
                    os.path.basename(path),
                    sz,
                    template=self.caption_template,
                    folder=os.path.basename(os.path.dirname(path)),
                )
                msg_thread_id = resolve_folder_thread(path, self.folder_threads, self.thread_id)

                if needs_split:
                    if self.min_free_disk_mb > 0:
                        d_guard = evaluate_disk_space_guard(
                            get_disk_free_mb(self.split_staging_dir),
                            self.min_free_disk_mb,
                        )
                        if d_guard["low"]:
                            msg_disk = (
                                f"Low staging disk space ({d_guard['free_label']} free < "
                                f"{format_min_free_disk_mb(self.min_free_disk_mb)})"
                            )
                            self.on_log(f"💾  Skipped split for {os.path.basename(path)} — {msg_disk}", "warn")
                            self._emit_item(path, "Telegram", "Error", 0.0, 0, msg_disk)
                            self.on_skip("error")
                            continue
                    self._emit_item(path, "Telegram", "Uploading", 0.0, 0, f"Splitting into {self.split_chunk_mb} MB parts…")
                    self.on_stat(f"Splitting {os.path.basename(path)}…")
                    parts = []
                    success = False
                    last_error = ""
                    last_attempt = 0
                    try:
                        split_res = split_file_into_chunks(
                            path,
                            self.split_staging_dir,
                            chunk_mb=self.split_chunk_mb,
                            stop_event=self.cancel_event,
                        )
                        if split_res.get("cancelled") or not split_res.get("parts"):
                            last_error = "Split cancelled"
                        else:
                            parts = split_res["parts"]
                            n_parts = len(parts)
                            self.on_log(
                                f"🧩  Split {os.path.basename(path)} ({format_bytes(sz)}) into {n_parts} part(s) (<= {self.split_chunk_mb} MB each)",
                                "accent2",
                            )
                            all_ok = True
                            for idx_p, part_path in enumerate(parts, start=1):
                                if not self.active or self.cancel_event.is_set():
                                    all_ok = False
                                    break
                                part_sz = os.path.getsize(part_path)
                                part_name = os.path.basename(part_path)
                                part_cap = f"{base_cap}\n🧩 Part {idx_p}/{n_parts} ({format_bytes(part_sz)})"
                                off = (idx_p - 1) / n_parts
                                span = 1.0 / n_parts
                                ok, used_att, err_txt = await self._send_document_with_retry(
                                    bot,
                                    part_path,
                                    path,
                                    part_cap,
                                    part_name,
                                    part_sz,
                                    progress_offset=off,
                                    progress_span=span,
                                    status_prefix=f"Telegram [{idx_p}/{n_parts}]",
                                    message_thread_id=msg_thread_id,
                                )
                                last_attempt = used_att
                                if not ok:
                                    all_ok = False
                                    last_error = err_txt
                                    break
                                if self.DELAY > 0 and idx_p < n_parts:
                                    await asyncio.sleep(self.DELAY)
                            if all_ok:
                                self.history.add(key)
                                self.on_log(f"✅  {os.path.basename(path)}  ({format_bytes(sz)} in {n_parts} parts)", "done")
                                self._emit_item(path, "Telegram", "Completed", 1.0, last_attempt - 1, f"Uploaded to Telegram ({n_parts} parts)")
                                self.on_count(1)
                                success = True
                    except Exception as exc:
                        last_error = str(exc)
                        self.on_log(f"❌  Split upload error: {os.path.basename(path)} — {exc}", "err")
                    finally:
                        cleanup_split_parts(parts)

                    if not success and self.active:
                        self.on_log(
                            f"💀  Gave up on split upload: {os.path.basename(path)}",
                            "err",
                        )
                        self._emit_item(path, "Telegram", "Error", 0.0, last_attempt or self.MAX_RETRIES, last_error or "Split upload failed")
                        self.on_skip("error")
                    self.on_stat("Watching…")
                    continue

                self._emit_item(path, "Telegram", "Uploading", 0.0, 0, "Starting Telegram upload")
                self.on_stat(f"Uploading {os.path.basename(path)}…")
                success, used_attempt, last_error = await self._send_document_with_retry(
                    bot,
                    path,
                    path,
                    base_cap,
                    os.path.basename(path),
                    sz,
                    message_thread_id=msg_thread_id,
                )
                if success:
                    self.history.add(key)
                    self.on_log(f"✅  {os.path.basename(path)}  ({format_bytes(sz)})", "done")
                    self._emit_item(path, "Telegram", "Completed", 1.0, used_attempt - 1, "Uploaded to Telegram")
                    self.on_count(1)
                    if self.DELAY > 0:
                        await asyncio.sleep(self.DELAY)
                elif self.active:
                    self.on_log(
                        f"💀  Gave up after {self.MAX_RETRIES} attempts: {os.path.basename(path)}",
                        "err",
                    )
                    self._emit_item(path, "Telegram", "Error", 0.0, self.MAX_RETRIES, last_error or "Telegram upload failed")
                    self.on_skip("error")

                self.on_stat("Watching…")


# ── Folder Watcher (Smart Ignore + atomic on_moved + optional on_modified) ────


class FolderWatcher(FileSystemEventHandler):
    def __init__(
        self,
        sinks,
        exts,
        log_cb,
        stability_enabled=True,
        stability_delay=2.0,
        file_filter: FileFilter | None = None,
        watch_modified: bool = False,
        is_paused_cb=None,
        folder_destinations: dict | None = None,
        folder_path: str = "",
        tg_sink=None,
        drive_sink=None,
        tg_enabled: bool = True,
        drive_enabled: bool = False,
        folder_ignore_patterns: dict | None = None,
        upload_delay: float = 0.0,
        stop_event: threading.Event | None = None,
    ):
        self.sinks = sinks
        self.exts = {e.lower() for e in (exts or [])}
        self.log = log_cb
        self.stability_enabled = stability_enabled
        self.stability_delay = max(0.2, float(stability_delay or 2.0))
        self.upload_delay = max(0.0, float(upload_delay or 0.0))
        self.stop_event = stop_event or threading.Event()
        base_filter = file_filter or FileFilter(exts=self.exts, smart_ignore=True)
        self.folder_ignore_patterns = dict(folder_ignore_patterns) if isinstance(folder_ignore_patterns, dict) else None
        self.folder_path = str(folder_path or "")
        self.file_filter = resolve_folder_filter(self.folder_path, base_filter, self.folder_ignore_patterns)
        self.watch_modified = bool(watch_modified)
        self.is_paused_cb = is_paused_cb or (lambda: False)
        self.folder_destinations = dict(folder_destinations) if isinstance(folder_destinations, dict) else None
        self.tg_sink = tg_sink
        self.drive_sink = drive_sink
        self.tg_enabled = bool(tg_enabled)
        self.drive_enabled = bool(drive_enabled)
        self._pending = set()
        self._pending_deadlines: dict[str, float] = {}
        self._flush_wake = threading.Event()
        self._recent_mod = {}
        self._lock = threading.Lock()

    def pending_delay_snapshot(self, now_mono: float | None = None) -> list[tuple[str, float]]:
        """Return (path, seconds_remaining) for files currently waiting in the grace period."""
        now = time.monotonic() if now_mono is None else float(now_mono)
        with self._lock:
            items = [(p, max(0.0, dl - now)) for p, dl in self._pending_deadlines.items()]
        items.sort(key=lambda pair: pair[1])
        return items

    def flush_pending_delays(self) -> int:
        """Immediately wake any files currently waiting in the grace window so they enqueue now."""
        with self._lock:
            count = len(self._pending_deadlines)
            wake_ev = self._flush_wake
            self._flush_wake = threading.Event()
        wake_ev.set()
        return count

    def _effective_filter(self, path: str) -> FileFilter:
        if self.folder_ignore_patterns and not self.folder_path:
            return resolve_folder_filter(path, self.file_filter, self.folder_ignore_patterns)
        return self.file_filter

    def _target_sinks(self, path: str) -> list:
        if self.folder_destinations and (self.tg_sink is not None or self.drive_sink is not None):
            use_tg, use_gd = resolve_folder_route(
                path or self.folder_path,
                self.folder_destinations,
                tg_enabled=self.tg_enabled,
                drive_enabled=self.drive_enabled,
            )
            chosen = []
            if use_tg and self.tg_sink is not None:
                chosen.append(self.tg_sink)
            if use_gd and self.drive_sink is not None:
                chosen.append(self.drive_sink)
            return chosen
        return list(self.sinks)

    def _handle_path(self, path: str, label: str = "New"):
        if not path or self.is_paused_cb() or self.stop_event.is_set():
            return
        ok, _reason = self._effective_filter(path).should_include_path(path)
        if not ok:
            return
        with self._lock:
            if path in self._pending:
                return
            self._pending.add(path)
        delay_s = max(0.0, float(self.upload_delay or 0.0))
        if delay_s > 0:
            self.log(
                f"⏳  {label} (waiting {format_upload_delay_compact(int(round(delay_s)))} for edits/renames): {os.path.basename(path)}",
                "accent2",
            )
        else:
            self.log(f"📄  {label}: {os.path.basename(path)}", "accent2")
        threading.Thread(target=self._wait_and_enqueue, args=(path,), daemon=True).start()

    def on_created(self, event):
        if getattr(event, "is_directory", False):
            return
        self._handle_path(event.src_path, "New")

    def on_moved(self, event):
        """Catch atomic saves (e.g. Word/VS Code/Chrome temp -> final filename)."""
        if getattr(event, "is_directory", False):
            return
        dest = getattr(event, "dest_path", "")
        if dest:
            self._handle_path(dest, "Saved")

    def on_modified(self, event):
        if not self.watch_modified or getattr(event, "is_directory", False):
            return
        path = getattr(event, "src_path", "")
        if not path:
            return
        now = time.monotonic()
        with self._lock:
            last = self._recent_mod.get(path, 0.0)
            if now - last < max(1.0, self.stability_delay * 1.5):
                return
            self._recent_mod[path] = now
            if len(self._recent_mod) > 2000:
                cutoff = now - 60.0
                self._recent_mod = {k: v for k, v in self._recent_mod.items() if v >= cutoff}
        self._handle_path(path, "Modified")

    @staticmethod
    def _file_stat_sig(path: str):
        try:
            st = os.stat(path)
            return (st.st_size, st.st_mtime_ns)
        except OSError:
            return None

    def _wait_and_enqueue(self, p):
        try:
            # 1. Grace period before opening/uploading so the user can freely rename or edit new files
            #    without Windows "file is open in another process" locks. Never opens a file handle!
            delay_s = max(0.0, float(self.upload_delay or 0.0))
            if delay_s > 0.0:
                last_sig = self._file_stat_sig(p)
                deadline = time.monotonic() + delay_s
                with self._lock:
                    local_wake = self._flush_wake
                    self._pending_deadlines[p] = deadline
                while True:
                    if self.stop_event.is_set() or self.is_paused_cb():
                        return
                    if local_wake.is_set():
                        break
                    if not os.path.exists(p):
                        # File was renamed or deleted during the grace window — exit quietly
                        return
                    cur_sig = self._file_stat_sig(p)
                    if cur_sig is not None and last_sig is not None and cur_sig != last_sig:
                        # File was edited during the grace window — restart countdown from latest edit
                        last_sig = cur_sig
                        cur_delay = max(0.0, float(self.upload_delay or 0.0))
                        deadline = time.monotonic() + cur_delay
                        with self._lock:
                            self._pending_deadlines[p] = deadline
                    elif last_sig is None and cur_sig is not None:
                        last_sig = cur_sig
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        break
                    if local_wake.wait(min(0.4, remaining)):
                        break
                with self._lock:
                    self._pending_deadlines.pop(p, None)

            # 2. Short write-stability check
            if self.stability_enabled:
                last = None
                while os.path.exists(p):
                    if self.stop_event.is_set():
                        return
                    state = self._file_stat_sig(p)
                    if state and state == last:
                        break
                    last = state
                    if self.stop_event.wait(self.stability_delay):
                        return

            if not self.stop_event.is_set() and os.path.exists(p) and not self.is_paused_cb():
                ok, reason = self._effective_filter(p).should_include_file(p)
                if not ok:
                    if reason in {"min_size", "max_size", "max_age"}:
                        self.log(f"⏭  Filter skipped ({reason}): {os.path.basename(p)}", "sub")
                    return
                for sink in self._target_sinks(p):
                    sink.enqueue(p)
        finally:
            with self._lock:
                self._pending_deadlines.pop(p, None)
                self._pending.discard(p)


# ── Custom Modern Widgets ─────────────────────────────────────────────────────


class ScrollableFrame(tk.Frame):
    """Smooth vertically scrollable container with mousewheel & width sync."""

    def __init__(self, parent, bg, **kw):
        super().__init__(parent, bg=bg, **kw)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, bg=bg, bd=0, highlightthickness=0)
        self.vscroll = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.inner.grid_columnconfigure(0, weight=1)
        self._win_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.vscroll.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vscroll.grid(row=0, column=1, sticky="ns")

        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)
        self.inner.bind("<Enter>", self._bind_wheel)
        self.inner.bind("<Leave>", self._unbind_wheel)
        self.bind("<Destroy>", self._unbind_wheel)

    def _on_inner_configure(self, _event=None):
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except tk.TclError:
            pass

    def _on_canvas_configure(self, event):
        try:
            self.canvas.itemconfigure(self._win_id, width=event.width)
        except tk.TclError:
            pass

    def _bind_wheel(self, _event=None):
        try:
            self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)
            self.canvas.bind_all("<Button-4>", self._on_mousewheel)
            self.canvas.bind_all("<Button-5>", self._on_mousewheel)
        except tk.TclError:
            pass

    def _unbind_wheel(self, _event=None):
        try:
            self.canvas.unbind_all("<MouseWheel>")
            self.canvas.unbind_all("<Button-4>")
            self.canvas.unbind_all("<Button-5>")
        except tk.TclError:
            pass

    def _on_mousewheel(self, event):
        try:
            if not self.canvas.winfo_exists():
                return
            bbox = self.canvas.bbox("all")
            if not bbox or (bbox[3] - bbox[1]) <= self.canvas.winfo_height():
                return
            if getattr(event, "num", None) == 4:
                delta = -1
            elif getattr(event, "num", None) == 5:
                delta = 1
            else:
                delta = int(-1 * (event.delta / 120)) if event.delta else 0
            if delta:
                self.canvas.yview_scroll(delta, "units")
        except tk.TclError:
            pass


def draw_capsule_bar(canvas: tk.Canvas, value: float, track_color: str, fill_color: str, width: int | None = None, height: int | None = None):
    """Render a crisp pill-shaped progress/coverage bar on a Tk Canvas."""
    try:
        w = int(width if width is not None else canvas.winfo_width())
        h = int(height if height is not None else canvas.winfo_height())
        if w < 4 or h < 2:
            return
        canvas.delete("all")
        r = h / 2
        if w <= h:
            canvas.create_oval(0, 0, w, h, fill=track_color, outline="")
        else:
            canvas.create_oval(0, 0, h, h, fill=track_color, outline="")
            canvas.create_oval(w - h, 0, w, h, fill=track_color, outline="")
            canvas.create_rectangle(r, 0, max(r, w - r), h, fill=track_color, outline="")
        ratio = max(0.0, min(1.0, float(value or 0.0)))
        fill_w = int(w * ratio)
        if fill_w > 0:
            if fill_w < h:
                canvas.create_oval(0, 0, max(h, fill_w), h, fill=fill_color, outline="")
            else:
                canvas.create_oval(0, 0, h, h, fill=fill_color, outline="")
                canvas.create_oval(fill_w - h, 0, fill_w, h, fill=fill_color, outline="")
                canvas.create_rectangle(r, 0, max(r, fill_w - r), h, fill=fill_color, outline="")
    except tk.TclError:
        pass


class LiveProgressBar(tk.Canvas):
    """Crisp flat rounded progress bar matching the active theme."""

    def __init__(self, parent, C, height=10, **kw):
        super().__init__(parent, bg=C["prog_bg"], height=height, bd=0, highlightthickness=0, **kw)
        self.C = C
        self._value = 0.0
        self.bind("<Configure>", lambda _e: self._draw())

    def set_progress(self, value: float | None):
        self._value = 0.0 if value is None else max(0.0, min(1.0, float(value)))
        self._draw()

    def _draw(self):
        color = self.C["done"] if self._value >= 0.999 else self.C["accent"]
        draw_capsule_bar(self, self._value, self.C["prog_bg"], color)


class SpeedGraph(tk.Canvas):
    N = 60

    def __init__(self, parent, C, **kw):
        super().__init__(parent, bg=C["graph_bg"], bd=0, highlightthickness=0, **kw)
        self.C = C
        self.pts = deque([0.0] * self.N, maxlen=self.N)
        self._hover_idx: int | None = None
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)

    def push(self, v):
        self.pts.append(float(v or 0.0))
        self._draw()

    def _on_motion(self, event):
        try:
            w = self.winfo_width()
            if w < 10:
                return
            idx = max(0, min(self.N - 1, int(round((event.x / max(1, w - 1)) * (self.N - 1)))))
            if idx != self._hover_idx:
                self._hover_idx = idx
                self._draw()
        except tk.TclError:
            pass

    def _on_leave(self, _event=None):
        if self._hover_idx is not None:
            self._hover_idx = None
            self._draw()

    @staticmethod
    def _fmt_rate(bps: float) -> str:
        return f"{bps / 1024:.1f} KB/s" if bps < 1048576 else f"{bps / 1048576:.2f} MB/s"

    def _draw(self):
        C = self.C
        w, h = self.winfo_width(), self.winfo_height()
        if w < 4 or h < 4:
            return
        self.delete("all")
        for i in range(4):
            y = int(h * i / 4)
            self.create_line(0, y, w, y, fill=C["border"], dash=(2, 6))
        pts = list(self.pts)
        mx = max(max(pts), 1.0)
        xs = [int(w * i / (self.N - 1)) for i in range(self.N)]
        ys = [int(h - (v / mx) * (h - 8) - 2) for v in pts]
        poly = [0, h] + [x for pair in zip(xs, ys) for x in pair] + [w, h]
        self.create_polygon(poly, fill=C["graph_fi"], outline="")
        for i in range(len(xs) - 1):
            self.create_line(xs[i], ys[i], xs[i + 1], ys[i + 1], fill=C["graph_ln"], width=2, smooth=True)
        nz = [v for v in pts if v > 0]
        if nz:
            avg_bps = sum(nz) / len(nz)
            avg_y = int(h - (avg_bps / mx) * (h - 8) - 2)
            self.create_line(0, avg_y, w, avg_y, fill=C["purple"], dash=(4, 4))
            self.create_text(w - 8, max(16, avg_y - 7), text=f"Avg {self._fmt_rate(avg_bps)}", anchor="se", fill=C["purple"], font=("Consolas", 7, "bold"))
        if pts and pts[-1] > 0:
            lx, ly = xs[-1], ys[-1]
            self.create_oval(lx - 5, ly - 5, lx + 5, ly + 5, fill=C["graph_fi"], outline="")
            self.create_oval(lx - 3, ly - 3, lx + 3, ly + 3, fill=C["accent"], outline=C["card"], width=1)
        pk = max(pts)
        if pk > 0:
            self.create_text(6, 6, text=self._fmt_rate(pk), anchor="nw", fill=C["sub"], font=("Consolas", 7))
            self.create_text(6, int(h * 0.5) - 2, text=self._fmt_rate(pk * 0.5), anchor="sw", fill=C["sub"], font=("Consolas", 7))
        self.create_text(w - 8, 6, text=f"Peak {self._fmt_rate(pk)}", anchor="ne", fill=C["graph_ln"], font=("Consolas", 8, "bold"))

        if self._hover_idx is not None and 0 <= self._hover_idx < len(pts):
            hx, hy = xs[self._hover_idx], ys[self._hover_idx]
            val = pts[self._hover_idx]
            self.create_line(hx, 2, hx, h - 2, fill=C["accent2"], dash=(3, 3))
            self.create_oval(hx - 4, hy - 4, hx + 4, hy + 4, fill=C["accent"], outline=C["card"], width=1.5)
            tip = f"{self._fmt_rate(val)}"
            tw = max(72, len(tip) * 7 + 12)
            px0 = max(6, min(w - tw - 6, hx - tw // 2))
            py0 = max(4, min(h - 22, hy - 22))
            self.create_rectangle(px0, py0, px0 + tw, py0 + 18, fill=C["card2"], outline=C["accent"], width=1)
            self.create_text(px0 + tw / 2, py0 + 9, text=tip, fill=C["text"], font=("Consolas", 7, "bold"))


class DailyTrendChart(tk.Canvas):
    """Crisp 7-day bar chart for uploaded file counts with hover inspection across themes."""

    def __init__(self, parent, C: dict, series: list[dict], on_hover=None, **kw):
        super().__init__(parent, bg=C["graph_bg"], bd=0, highlightthickness=0, **kw)
        self.C = C
        self.series = list(series or [])
        self._on_hover = on_hover
        self._hover_idx: int | None = None
        self._slot_bounds: list[tuple[float, float, dict]] = []
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Motion>", self._handle_motion)
        self.bind("<Leave>", self._handle_leave)

    def set_series(self, series: list[dict]):
        self.series = list(series or [])
        self._hover_idx = None
        self._draw()

    def _handle_motion(self, event):
        if not self._slot_bounds:
            return
        hit = None
        for idx, (x0, x1, _entry) in enumerate(self._slot_bounds):
            if x0 <= event.x <= x1:
                hit = idx
                break
        if hit != self._hover_idx:
            self._hover_idx = hit
            self._draw()
            if self._on_hover:
                self._on_hover(self._slot_bounds[hit][2] if hit is not None else None)

    def _handle_leave(self, _event=None):
        if self._hover_idx is not None:
            self._hover_idx = None
            self._draw()
        if self._on_hover:
            self._on_hover(None)

    def _draw(self):
        C = self.C
        try:
            w, h = self.winfo_width(), self.winfo_height()
            if w < 20 or h < 20:
                return
            self.delete("all")
            self._slot_bounds = []
            pad_x, pad_top, pad_bot = 16, 20, 26
            plot_w = max(10, w - pad_x * 2)
            plot_h = max(10, h - pad_top - pad_bot)
            for frac in (0.0, 0.5, 1.0):
                y = pad_top + int(plot_h * (1.0 - frac))
                self.create_line(pad_x, y, w - pad_x, y, fill=C["border"], dash=(2, 5))

            if not self.series:
                self.create_text(w // 2, h // 2, text="No daily data yet", fill=C["sub"], font=("Segoe UI", 9))
                return

            n = len(self.series)
            vals = [int(d.get("uploaded", 0) or 0) for d in self.series]
            mx = max(vals + [1])
            avg_val = sum(vals) / max(1, n)
            slot_w = plot_w / max(1, n)
            bar_w = max(8, min(36, int(slot_w * 0.55)))
            base_y = pad_top + plot_h
            label_step = 1 if (n <= 7 or slot_w >= 44) else 2

            if avg_val > 0:
                avg_y = base_y - max(2, int((avg_val / mx) * (plot_h - 6)))
                self.create_line(pad_x, avg_y, w - pad_x, avg_y, fill=C["purple"], dash=(4, 4))
                self.create_text(
                    pad_x + 4,
                    max(pad_top, avg_y - 7),
                    text=f"avg {avg_val:.1f}",
                    anchor="w",
                    fill=C["purple"],
                    font=("Consolas", 7, "bold"),
                )

            hover_pill = None
            for idx, entry in enumerate(self.series):
                val = int(entry.get("uploaded", 0) or 0)
                is_today = idx == n - 1
                is_hover = idx == self._hover_idx
                slot_x0 = pad_x + slot_w * idx
                slot_x1 = slot_x0 + slot_w
                self._slot_bounds.append((slot_x0, slot_x1, entry))

                cx = slot_x0 + slot_w * 0.5
                x0 = int(cx - bar_w / 2)
                x1 = int(cx + bar_w / 2)
                if is_hover:
                    self.create_rectangle(int(slot_x0 + 2), pad_top - 4, int(slot_x1 - 2), base_y, fill=C["card2"], outline="")
                bar_h = int((val / mx) * (plot_h - 6)) if val > 0 else 2
                y0 = base_y - max(2, bar_h)
                if is_hover and val > 0:
                    fill_c = C["accent_hover"] if is_today else C["accent2_hover"]
                else:
                    fill_c = C["accent"] if (is_today and val > 0) else (C["accent2"] if val > 0 else C["border"])

                # Top-rounded bar silhouette
                cap_r = min(5, max(0, (x1 - x0) // 2), max(0, (base_y - y0) // 2))
                if cap_r >= 2 and val > 0:
                    self.create_oval(x0, y0, x0 + cap_r * 2, y0 + cap_r * 2, fill=fill_c, outline="")
                    self.create_oval(x1 - cap_r * 2, y0, x1, y0 + cap_r * 2, fill=fill_c, outline="")
                    self.create_rectangle(x0 + cap_r, y0, x1 - cap_r, y0 + cap_r, fill=fill_c, outline="")
                    self.create_rectangle(x0, y0 + cap_r, x1, base_y, fill=fill_c, outline="")
                else:
                    self.create_rectangle(x0, y0, x1, base_y, fill=fill_c, outline=C["accent"] if is_hover else "", width=1 if is_hover else 0)
                if val > 0 and not is_hover and (slot_w >= 26 or is_today):
                    self.create_text(
                        cx,
                        max(10, y0 - 8),
                        text=f"{val:,}",
                        fill=C["accent"] if is_today else C["text"],
                        font=("Consolas", 8, "bold"),
                    )
                if is_hover:
                    hover_pill = (cx, y0, entry)
                if (idx % label_step == 0) or is_today or is_hover:
                    self.create_text(
                        cx,
                        base_y + 12,
                        text=str(entry.get("label", "")),
                        fill=C["accent"] if (is_today or is_hover) else C["sub"],
                        font=("Segoe UI", 8, "bold" if (is_today or is_hover) else "normal"),
                    )
            if hover_pill is not None:
                h_cx, h_y0, h_entry = hover_pill
                pill_txt = f"{h_entry.get('label', '')}: {int(h_entry.get('uploaded', 0) or 0):,} • {format_bytes(h_entry.get('bytes', 0))}"
                pill_w = max(84, len(pill_txt) * 6 + 14)
                px0 = max(pad_x, min(w - pad_x - pill_w, int(h_cx - pill_w / 2)))
                px1 = px0 + pill_w
                py1 = max(22, min(base_y - 6, h_y0 - 4))
                py0 = py1 - 18
                self.create_rectangle(px0, py0, px1, py1, fill=C["card2"], outline=C["accent"], width=1)
                self.create_text((px0 + px1) / 2, (py0 + py1) / 2, text=pill_txt, fill=C["text"], font=("Consolas", 7, "bold"))
        except tk.TclError:
            pass


class ToolTip:
    """Lightweight themed hover tooltip that never steals window focus."""

    def __init__(self, widget, text: str, C: dict, delay_ms: int = 450):
        self.widget = widget
        self.text = text
        self.C = C
        self.delay_ms = delay_ms
        self._after_id = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        if not self.text:
            return
        try:
            self._after_id = self.widget.after(self.delay_ms, self._show)
        except tk.TclError:
            pass

    def _cancel(self):
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _show(self):
        self._after_id = None
        try:
            if not self.widget.winfo_exists() or self._tip is not None:
                return
            x = self.widget.winfo_rootx() + 12
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            tip = tk.Toplevel(self.widget)
            tip.wm_overrideredirect(True)
            tip.wm_geometry(f"+{x}+{y}")
            lbl = tk.Label(
                tip,
                text=self.text,
                bg=self.C["card2"],
                fg=self.C["text"],
                font=("Segoe UI", 8),
                padx=10,
                pady=5,
                highlightbackground=self.C["accent"],
                highlightthickness=1,
            )
            lbl.pack()
            self._tip = tip
        except tk.TclError:
            self._tip = None

    def _hide(self, _event=None):
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None


# ── Main Application ──────────────────────────────────────────────────────────


class App(tk.Tk):
    def __init__(self, start_minimized_arg: bool = False, post_update_arg: bool = False):
        enable_high_dpi()
        super().__init__()
        self.title(f"TelegramBackup {VERSION}  •  {AUTHOR}")
        self.geometry("1180x760")
        self.minsize(960, 640)
        self.resizable(True, True)
        self._start_minimized_arg = bool(start_minimized_arg)
        self._post_update_arg = bool(post_update_arg)
        self._update_receipt = consume_update_receipt(VERSION)

        cfg = load_cfg()
        theme_val = cfg.get("theme", "dark")
        if theme_val not in THEMES:
            theme_val = "dark"
        self.theme_name = tk.StringVar(value=theme_val)
        self.C = THEMES[theme_val]

        # Core settings (100% backward-compatible keys + v5 defaults)
        self.v_token = tk.StringVar(value=cfg.get("token", ""))
        self.v_chat = tk.StringVar(value=cfg.get("chat_id", ""))
        self.v_show_token = tk.BooleanVar(value=False)
        self.v_telegram_thread_id = tk.StringVar(value=format_telegram_thread_id(cfg.get("telegram_thread_id", "")))
        self.v_caption_template = tk.StringVar(value=str(cfg.get("caption_template", "")))
        self.v_split_large_files = tk.BooleanVar(value=bool(cfg.get("split_large_files", False)))
        init_chunk_mb = clamp_split_chunk_mb(cfg.get("split_chunk_mb", 45))
        self.v_split_chunk_mb = tk.StringVar(value=str(init_chunk_mb))
        self.v_split_chunk_label = tk.StringVar(value=f"{init_chunk_mb} MB")
        self.v_telegram_enabled = tk.BooleanVar(value=cfg.get("telegram_enabled", True))
        self.v_drive_enabled = tk.BooleanVar(value=cfg.get("drive_enabled", False))
        self.v_drive_credentials = tk.StringVar(value=cfg.get("drive_credentials", ""))
        self.v_drive_folder_id = tk.StringVar(value=cfg.get("drive_folder_id", ""))
        self.v_drive_folder_name = tk.StringVar(value=cfg.get("drive_folder_name", "TelegramBackup"))
        self.v_drive_mirror_folders = tk.BooleanVar(value=bool(cfg.get("drive_mirror_folders", False)))
        self.v_drive_status = tk.StringVar(value="Ready" if cfg.get("drive_credentials") else "Not configured")

        self.v_sub = tk.BooleanVar(value=cfg.get("subfolders", True))
        self.v_autostart = tk.BooleanVar(value=cfg.get("autostart", False))
        self.v_bg_mode = tk.BooleanVar(value=cfg.get("bg_mode", True))
        self.v_min_tray = tk.BooleanVar(value=cfg.get("min_tray", True))
        self.v_all_files = tk.BooleanVar(value=cfg.get("all_files", True))
        self.v_start_minimized = tk.BooleanVar(value=cfg.get("start_minimized", False))
        self.v_notifications = tk.BooleanVar(value=cfg.get("notifications", True))
        self.v_auto_check_updates = tk.BooleanVar(value=cfg.get("auto_check_updates", True))
        self._skipped_update_version = str(cfg.get("skipped_update_version", "") or "")
        self.v_update_status = tk.StringVar(value=f"Running {VERSION} — not checked yet")
        self._update_info: dict | None = None
        self._checking_updates = False
        self._last_update_dlg = None

        # v5.17 Eco Sleep-Cycle & Power Saver config
        self.v_eco_mode = tk.BooleanVar(value=bool(cfg.get("eco_mode_enabled", True)))
        init_eco_wake = parse_eco_wake_minutes(cfg.get("eco_wake_interval_minutes", DEFAULT_ECO_WAKE_MINUTES))
        init_eco_active = parse_eco_active_minutes(cfg.get("eco_active_limit_minutes", DEFAULT_ECO_ACTIVE_LIMIT_MINUTES))
        self.v_eco_wake_label = tk.StringVar(value=format_eco_wake_interval(init_eco_wake))
        self.v_eco_active_label = tk.StringVar(value=format_eco_active_limit(init_eco_active))
        self.v_eco_power_throttle = tk.BooleanVar(value=bool(cfg.get("eco_power_throttle", True)))
        init_power_guard = parse_power_guard_mode(cfg.get("power_guard_mode", "off"))
        self.v_power_guard_label = tk.StringVar(value=format_power_guard_mode(init_power_guard))
        self.v_daily_digest_enabled = tk.BooleanVar(value=bool(cfg.get("daily_digest_enabled", False)))
        self.v_daily_digest_time = tk.StringVar(value=str(cfg.get("daily_digest_time", DAILY_DIGEST_DEFAULT_TIME)))
        self.v_daily_digest_weekdays = tk.BooleanVar(value=bool(cfg.get("daily_digest_weekdays_only", False)))
        self._last_power_status = get_windows_power_status()
        self.v_power_pill = tk.StringVar(value=self._format_power_pill_text(self._last_power_status, init_power_guard))
        init_min_disk = parse_min_free_disk_mb(cfg.get("min_free_disk_mb", DEFAULT_MIN_FREE_DISK_MB))
        self.v_min_free_disk_label = tk.StringVar(value=format_min_free_disk_mb(init_min_disk))
        init_free_mb = get_disk_free_mb(tempfile.gettempdir())
        self.v_free_disk_status = tk.StringVar(value=evaluate_disk_space_guard(init_free_mb, init_min_disk)["free_label"])
        init_ram = get_process_memory_mb()
        self.v_ram_status = tk.StringVar(value=(f"{init_ram:.0f} MB" if init_ram > 0 else "Low-RAM Mode"))
        self.v_stability_enabled = tk.BooleanVar(value=cfg.get("stability_enabled", True))
        self.v_stability_delay = tk.StringVar(value=str(cfg.get("stability_delay", 2)))
        self.v_retry_count = tk.StringVar(value=str(cfg.get("retry_count", 5)))
        self.v_retry_delay = tk.StringVar(value=str(cfg.get("retry_delay", 2)))
        init_bw = parse_limit(cfg.get("bandwidth_limit", 0))
        self.v_bandwidth = tk.StringVar(value=str(init_bw))
        self.v_limit_label = tk.StringVar(value=format_limit(init_bw))
        self.v_custom_bandwidth = tk.StringVar(value=str(cfg.get("custom_bandwidth", "")))
        init_eff_bw = parse_limit(self.v_custom_bandwidth.get().strip()) if self.v_custom_bandwidth.get().strip() else init_bw
        self.v_limit_badge = tk.StringVar(value=f"Limit: {format_limit(init_eff_bw)}")
        init_quota_mb = parse_data_quota(cfg.get("daily_quota_mb", 0))
        self.v_daily_quota_mb = tk.StringVar(value=str(init_quota_mb))
        self.v_daily_quota_label = tk.StringVar(value=format_data_quota(init_quota_mb))
        self.v_custom_quota = tk.StringVar(
            value=(format_data_quota(init_quota_mb) if init_quota_mb and init_quota_mb not in DAILY_QUOTA_PRESETS else "")
        )
        self.v_pause_offline = tk.BooleanVar(value=cfg.get("pause_when_offline", True))
        self.v_network_interval = tk.StringVar(value=str(cfg.get("network_check_interval", 30)))
        self.v_queue_warning = tk.StringVar(value=str(cfg.get("queue_warning", 2500)))

        # v5.0 Smart Ignore, size filters, modified watch & Quiet Hours
        self.v_smart_ignore = tk.BooleanVar(value=cfg.get("smart_ignore", True))
        self.v_ignore_patterns = tk.StringVar(value=", ".join(parse_ignore_patterns(cfg.get("ignore_patterns", []))))
        self.v_custom_exts = tk.StringVar(value=", ".join(parse_extensions(cfg.get("custom_extensions", []))))
        self.v_min_size_kb = tk.StringVar(value=str(cfg.get("min_file_size_kb", 0)))
        self.v_max_size_mb = tk.StringVar(value=str(cfg.get("max_file_size_mb", 0)))
        self.v_max_age_days = tk.StringVar(value=str(parse_max_age_days(cfg.get("max_file_age_days", 0))))
        self.v_watch_modified = tk.BooleanVar(value=cfg.get("watch_modified", False))
        self.v_quiet_enabled = tk.BooleanVar(value=cfg.get("quiet_hours_enabled", False))
        self.v_quiet_start = tk.StringVar(value=str(cfg.get("quiet_hours_start", "22:00")))
        self.v_quiet_end = tk.StringVar(value=str(cfg.get("quiet_hours_end", "07:00")))
        self.v_auto_rescan_label = tk.StringVar(
            value=format_rescan_interval(parse_rescan_interval(cfg.get("auto_rescan_minutes", 0)))
        )
        self.v_auto_retry_label = tk.StringVar(
            value=format_auto_retry_interval(parse_auto_retry_minutes(cfg.get("auto_retry_failed_minutes", 0)))
        )
        init_delay_s = parse_upload_delay_seconds(
            cfg.get("upload_delay_seconds", DEFAULT_UPLOAD_DELAY_SECONDS),
            default=DEFAULT_UPLOAD_DELAY_SECONDS,
        )
        self.v_upload_delay_label = tk.StringVar(value=format_upload_delay(init_delay_s))
        self._watchers = []
        self._watcher_stop = threading.Event()
        self.v_scan_on_startup = tk.BooleanVar(value=cfg.get("scan_on_startup", False))
        self.v_sched_scan_enabled = tk.BooleanVar(value=cfg.get("scheduled_scan_enabled", False))
        self.v_sched_scan_time = tk.StringVar(value=str(cfg.get("scheduled_scan_time", "21:00")))
        self.v_sched_scan_weekdays = tk.BooleanVar(value=cfg.get("scheduled_scan_weekdays_only", False))
        self.v_queue_priority_label = tk.StringVar(value=format_queue_priority(cfg.get("queue_priority", "fifo")))

        # Live UI StringVars
        self.v_status = tk.StringVar(value="Stopped")
        self.v_current = tk.StringVar(value="Idle — ready for new files")
        self.v_destination = tk.StringVar(value="—")
        self.v_progress_pct = tk.StringVar(value="0%")
        self.v_eta = tk.StringVar(value="")
        self.v_queue = tk.StringVar(value="0")
        self.v_folders_badge = tk.StringVar(value="")
        self.v_queue_badge = tk.StringVar(value="")
        self.v_avg_speed = tk.StringVar(value="0 KB/s")
        self.v_peak_speed = tk.StringVar(value="0 KB/s")
        self.v_today_data = tk.StringVar(value="0 B")
        self.v_health = tk.StringVar(value="Healthy")
        self.v_health_pill = tk.StringVar(value="● Healthy")
        self.v_queue_pill = tk.StringVar(value="📋 0")
        self.v_speed_pill = tk.StringVar(value="⚡ 0 KB/s")
        self.v_summary = tk.StringVar(value="Queue: 0  •  Speed: 0 KB/s  •  Health: Healthy")
        self.v_uploaded = tk.StringVar(value="0")
        self.v_skipped = tk.StringVar(value="0")
        self.v_size_skip = tk.StringVar(value="0")
        self.v_err_skip = tk.StringVar(value="0")
        self.v_dup_skip = tk.StringVar(value="0")
        self.v_folders_n = tk.StringVar(value="0 folders")
        self.v_files_n = tk.StringVar(value="Scanning…")
        self.v_coverage_n = tk.StringVar(value="Coverage: scanning…")
        self.v_speed = tk.StringVar(value="0 KB/s")

        saved_cats = set(cfg.get("categories", list(FILE_CATS.keys())))
        self.v_cats = {c: tk.BooleanVar(value=(c in saved_cats)) for c in FILE_CATS}
        self.watch_folders = list(cfg.get("watch_folders", []))
        self.paused_folders = set(cfg.get("paused_folders", []))
        raw_fd = cfg.get("folder_destinations", {})
        self.folder_destinations = (
            {str(k): normalize_folder_dest_mode(v) for k, v in raw_fd.items() if k}
            if isinstance(raw_fd, dict)
            else {}
        )
        raw_fi = cfg.get("folder_ignore_patterns", {})
        self.folder_ignore_patterns = (
            {str(k): parse_ignore_patterns(v) for k, v in raw_fi.items() if k and parse_ignore_patterns(v)}
            if isinstance(raw_fi, dict)
            else {}
        )
        raw_ft = cfg.get("folder_threads", {})
        self.folder_threads = (
            {str(k): format_telegram_thread_id(v) for k, v in raw_ft.items() if k and format_telegram_thread_id(v)}
            if isinstance(raw_ft, dict)
            else {}
        )
        self.folder_counts = {}
        self.folder_coverage = {}
        self._overall_coverage_pct = 0.0
        self._overall_coverage_ready = False
        self._counting_files = False
        self._scan_stop = threading.Event()

        self.n_uploaded = self.n_skipped = self.n_size = self.n_err = self.n_dup = 0
        self.speed_hist = deque([0.0] * 60, maxlen=60)
        self.current_progress = 0.0
        self.uploader = None
        self.drive_uploader = None
        self.drive_client = None
        self.sinks = []
        self.observers = []
        self.running = False
        self.paused = False
        self._quiet_paused = False
        self._quiet_override = False
        self._quota_paused = False
        self._quota_override_date = None
        self._power_paused = False
        self._power_override_date = None
        self._snooze_until: float | None = None
        self._snooze_paused = False
        self._snooze_after_id = None
        self._staged_archives: dict[str, set[str]] = {}
        self._archive_staging_dir = os.path.join(tempfile.gettempdir(), "TelegramBackup_Archives")
        self._split_staging_dir = os.path.join(tempfile.gettempdir(), "TelegramBackup_Splits")
        self.limiter = BandwidthLimiter(safe_int(self.v_bandwidth.get(), 0, 0))
        self.cancel_event = threading.Event()
        self.network_last = None
        self.network_last_check = 0.0
        self.stats = StatsManager()
        self.queue_items = {}
        self.queue_order = []
        self.cancelled_paths = set()
        self.tray_icon = None
        self._quitting = False

        self.cur_step = 0
        self.step_done = [False] * 8
        self._active_tab = "main"
        self._log_lines = []
        self._log_filter = tk.StringVar(value="All")
        self._log_search = tk.StringVar()
        self._log_search_trace_id = None
        self._queue_search = tk.StringVar()
        self._queue_status_filter = tk.StringVar(value="All")
        self._queue_dest_filter = tk.StringVar(value="All Destinations")
        self._queue_search_trace_id = None
        self._queue_sort_col = ""
        self._queue_sort_desc = False
        self._queue_summary_var = tk.StringVar(value="")
        self._queue_detail_var = tk.StringVar(value="Select a queue item to inspect transfer details, timestamp, or error reason.")
        self._filter_test_input = tk.StringVar()
        self._filter_test_trace_id = None
        self._custom_exts_trace_id = None
        self._max_age_trace_id = None
        self._tg_thread_trace_id = None
        self._last_auto_rescan = time.monotonic()
        self._last_auto_retry_failed = time.monotonic()
        self._last_scheduled_scan_date = None
        self._last_digest_date = None
        self._sending_digest = False
        self._settings_sf = None
        self._settings_sections: dict[str, tk.Widget] = {}
        self._last_fc_update_ts = 0.0
        self._scanning_folders = False
        self._eco_state = "real_time"
        self._eco_cycle_started_at: float | None = None
        self._eco_next_wake_at: float | None = None
        self._eco_after_id = None
        self._dash_log_errors_only = tk.BooleanVar(value=False)
        self._current_item_size = 0
        self._current_upload_path = ""
        self._last_bps = 0.0
        self._stats_days = 7
        self._toast_frame = None
        self._toast_after_id = None
        self._last_pending_dlg = None
        self._last_diag_dlg = None
        self._last_dup_dlg = None
        self._last_storage_dlg = None
        self._last_modified_dlg = None
        self._last_palette_dlg = None
        self._last_report_dlg = None
        self._last_shortcuts_dlg = None
        self._last_reassemble_dlg = None
        self._last_folder_rules_dlg = None
        self._last_snapshot_dlg = None
        self._folders_search = tk.StringVar()
        self._folders_status_filter = tk.StringVar(value="All")
        self._folders_sort_mode = tk.StringVar(value="Added Order")
        self._folders_search_trace_id = None
        self._caption_template_trace_id = None
        self.ui_events = queue.Queue()
        self.log_lock = threading.Lock()

        has_telegram = self.v_telegram_enabled.get() and cfg.get("token") and cfg.get("chat_id")
        has_drive = self.v_drive_enabled.get() and cfg.get("drive_credentials")
        if (has_telegram or has_drive) and self.watch_folders:
            self.cur_step = 8
            for i in range(8):
                self.step_done[i] = True

        self._set_window_icon()
        self._configure_ttk_styles()
        self.configure(bg=self.C["bg"])
        self._build_layout()
        self._bind_shortcuts()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # After an auto-update relaunch, always show the window visibly so the user sees proof
        post_upd = bool(self._post_update_arg or self._update_receipt is not None)
        start_min = bool(
            not post_upd
            and self.cur_step == 8
            and (self.v_start_minimized.get() or self._start_minimized_arg)
        )
        if self._update_receipt:
            if self._update_receipt.get("verified"):
                fr = self._update_receipt.get("from_version") or "previous"
                self._log(f"✅  Update verified: upgraded {fr} → {VERSION} (all settings preserved).", "done")
                self.after(600, lambda: self._show_toast(f"Updated to TelegramBackup {VERSION}!", "done", duration_ms=5000))
            else:
                tgt = self._update_receipt.get("to_version", "newer version")
                self._log(f"⚠️  Update to {tgt} did not complete — still running {VERSION}.", "warn")
        if self.cur_step == 8:
            self.after(400, self._start_backup)
            if start_min:
                self.after(150, self._apply_start_minimized)
        if start_min:
            self.after(600000, self._refresh_fc)
        else:
            self._refresh_fc()
        threading.Thread(
            target=lambda: (
                cleanup_stale_archives(self._archive_staging_dir, 24.0),
                cleanup_stale_splits(self._split_staging_dir, 24.0),
                cleanup_stale_history_tmps(os.path.dirname(HISTORY_FILE), 24.0),
                cleanup_old_exe_backup(),
            ),
            daemon=True,
        ).start()
        if self.v_eco_power_throttle.get():
            apply_windows_eco_mode(True)
        self.after(100, self._poll_ui_events)
        self.after(5000, self._quiet_hours_tick)
        self.after(30000, self._auto_rescan_tick)
        self.after(120, lambda: apply_windows_titlebar_theme(self, self.theme_name.get() == "dark"))
        if self.v_auto_check_updates.get() and not os.environ.get("TELEGRAMBACKUP_NO_AUTO_UPDATE_CHECK"):
            self.after(4500, lambda: self._check_updates_async(silent=True))

    # ── Window icon & ttk styling ─────────────────────────────────────────────

    def _set_window_icon(self):
        ico = resource_path(os.path.join("assets", "app_icon.ico"))
        if os.path.isfile(ico):
            try:
                self.iconbitmap(ico)
            except Exception:
                pass
            if TRAY_OK and Image is not None:
                try:
                    from PIL import ImageTk
                    with Image.open(ico) as im:
                        self._tk_icon = ImageTk.PhotoImage(im.convert("RGBA").resize((32, 32)))
                        self.iconphoto(True, self._tk_icon)
                except Exception:
                    pass

    def _configure_ttk_styles(self):
        C = self.C
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Treeview",
            background=C["bg"],
            foreground=C["text"],
            fieldbackground=C["bg"],
            borderwidth=0,
            rowheight=28,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Treeview.Heading",
            background=C["card2"],
            foreground=C["sub"],
            borderwidth=0,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "Treeview.Heading",
            background=[("active", C["hover"])],
            foreground=[("active", C["text"])],
        )
        style.map(
            "Treeview",
            background=[("selected", C["active_nav"])],
            foreground=[("selected", C["accent"])],
        )
        for sb_style in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
            style.configure(
                sb_style,
                background=C["tag"],
                troughcolor=C["card"],
                bordercolor=C["card"],
                lightcolor=C["tag"],
                darkcolor=C["tag"],
                arrowcolor=C["sub"],
                relief="flat",
                borderwidth=0,
            )
            style.map(
                sb_style,
                background=[("active", C["sub"]), ("pressed", C["accent"])],
                arrowcolor=[("active", C["text"])],
            )

    def _apply_start_minimized(self):
        if self._quitting:
            return
        if self.v_min_tray.get() and TRAY_OK:
            self.withdraw()
            if not self.tray_icon:
                self._start_tray()
            self._log("🔔  Started minimized to system tray.", "sub")
        else:
            self.iconify()
            self._log("🔔  Started minimized to taskbar.", "sub")

    def _apply_theme(self):
        self.C = THEMES[self.theme_name.get()]
        self._configure_ttk_styles()
        self.configure(bg=self.C["bg"])
        apply_windows_titlebar_theme(self, self.theme_name.get() == "dark")

    def _set_theme(self, mode: str):
        if mode not in THEMES or mode == self.theme_name.get():
            return
        self.theme_name.set(mode)
        self._apply_theme()
        self._save()
        self._rebuild()
        self._show_toast(f"Switched to {mode.title()} theme", "info")

    def _toggle_theme(self):
        self._set_theme("light" if self.theme_name.get() == "dark" else "dark")

    def _bind_shortcuts(self):
        """App-wide keyboard shortcuts active on Dashboard views."""
        tab_keys = ["main", "folders", "destinations", "filetypes", "activity", "stats", "settings"]
        for idx, tab in enumerate(tab_keys, start=1):
            self.bind(f"<Control-Key-{idx}>", lambda _e, t=tab: self._switch_tab(t) if self.cur_step == 8 else None)
        self.bind("<Control-u>", lambda _e: self._quick_upload_file() if self.cur_step == 8 else None)
        self.bind("<Control-U>", lambda _e: self._quick_upload_file() if self.cur_step == 8 else None)
        self.bind("<Control-p>", lambda _e: self._pause_resume() if self.cur_step == 8 else None)
        self.bind("<Control-P>", lambda _e: self._pause_resume() if self.cur_step == 8 else None)
        self.bind("<Control-f>", lambda _e: self._focus_queue_search() if self.cur_step == 8 else None)
        self.bind("<Control-F>", lambda _e: self._focus_queue_search() if self.cur_step == 8 else None)
        self.bind("<Control-k>", lambda _e: self._open_command_palette() if self.cur_step == 8 else None)
        self.bind("<Control-K>", lambda _e: self._open_command_palette() if self.cur_step == 8 else None)
        self.bind("<Control-m>", lambda _e: self._open_modified_detector() if self.cur_step == 8 else None)
        self.bind("<Control-M>", lambda _e: self._open_modified_detector() if self.cur_step == 8 else None)
        self.bind("<Control-r>", lambda _e: self._open_backup_report() if self.cur_step == 8 else None)
        self.bind("<Control-R>", lambda _e: self._open_backup_report() if self.cur_step == 8 else None)
        self.bind("<Control-Shift-Z>", lambda _e: self._zip_and_upload_folder() if self.cur_step == 8 else None)
        self.bind("<Control-Shift-z>", lambda _e: self._zip_and_upload_folder() if self.cur_step == 8 else None)
        self.bind("<F1>", lambda _e: self._open_shortcuts_modal() if self.cur_step == 8 else None)
        self.bind("<Control-Shift-T>", lambda _e: self._toggle_theme())
        self.bind("<Control-Shift-t>", lambda _e: self._toggle_theme())

    def _focus_queue_search(self):
        if self._active_tab != "activity":
            self._switch_tab("activity")
        entry = getattr(self, "_queue_search_entry", None)
        try:
            if entry and entry.winfo_exists():
                entry.focus_set()
                entry.selection_range(0, "end")
        except tk.TclError:
            pass

    def _recompute_health_status(self):
        """Synchronize live health indicator based on connectivity, queue errors, and folders."""
        q_sum = summarize_queue_items(self.queue_items)
        missing_dir = any(f and not os.path.isdir(f) for f in self.watch_folders)
        if self.network_last is False and self.v_pause_offline.get():
            health = "Offline"
        elif q_sum["errors"] > 0 or missing_dir:
            health = "Attention"
        else:
            health = "Healthy"
        self.v_health.set(health)
        self.v_health_pill.set(f"● {health}")
        self.v_queue_pill.set(f"📋 {self.v_queue.get()}")
        self.v_speed_pill.set(f"⚡ {self.v_speed.get()}")
        self.v_summary.set(f"Queue: {self.v_queue.get()}  •  Speed: {self.v_speed.get()}  •  Health: {health}")
        self._refresh_status_colors()

    @staticmethod
    def _format_power_pill_text(st: dict | None, guard_mode: str = "off") -> str:
        s = st or {}
        if not s.get("has_battery"):
            return "🔌 AC Guard" if guard_mode != "off" else "🔌 AC"
        pct = s.get("battery_pct")
        pct_s = f"{pct}%" if pct is not None else "?"
        if s.get("on_battery"):
            return f"🪫 {pct_s}"
        return f"🔌 {pct_s}"

    def _collect_grace_waiting(self) -> list[tuple[str, float]]:
        out: list[tuple[str, float]] = []
        now = time.monotonic()
        for w_h in getattr(self, "_watchers", []):
            if hasattr(w_h, "pending_delay_snapshot"):
                out.extend(w_h.pending_delay_snapshot(now_mono=now))
        out.sort(key=lambda pair: pair[1])
        return out

    def _flush_grace_waits(self):
        flushed = 0
        for w_h in getattr(self, "_watchers", []):
            if hasattr(w_h, "flush_pending_delays"):
                flushed += int(w_h.flush_pending_delays() or 0)
        if flushed > 0:
            self._log(f"⚡  Flushed grace delay for {flushed} waiting file(s) — queueing now.", "accent2")
            self._show_toast(f"Queued {flushed} waiting file(s) immediately", "done")
        else:
            self._show_toast("No files currently in grace delay", "info")
        self._refresh_dashboard_context()

    def _refresh_dashboard_context(self):
        bar = getattr(self, "_dash_context_bar", None)
        if not bar:
            return
        try:
            if not bar.winfo_exists():
                return
        except tk.TclError:
            return
        for w in bar.winfo_children():
            w.destroy()
        C = self.C
        q_sum = summarize_queue_items(self.queue_items)
        msg = None
        accent_c = C["warn"]
        btn_txt = None
        btn_cmd = None
        if self.running and self._snooze_paused:
            snz = evaluate_snooze_state(self._snooze_until)
            if snz["active"]:
                msg = f"⏱️  Backup snoozed — auto-resumes in {snz['remaining_label']}"
                accent_c = C["warn"]
                btn_txt = "Resume Now"
                btn_cmd = self._cancel_snooze
        elif self.running and self._quiet_paused:
            end_s = self.v_quiet_end.get().strip() or "07:00"
            msg = f"🌙  Quiet Hours active until {end_s} — uploads are paused automatically"
            accent_c = C["purple"]
            btn_txt = "Override Now"
            btn_cmd = self._override_quiet_hours
        elif self.running and self._quota_paused:
            snap = self.stats.snapshot()
            used_b = int(snap.get("data", {}).get("today", {}).get("bytes", 0) or 0)
            q_mb = self._current_quota_mb()
            msg = f"📊  Daily upload quota reached ({format_bytes(used_b)} / {format_data_quota(q_mb)}) — paused until midnight"
            accent_c = C["purple"]
            btn_txt = "Override Today"
            btn_cmd = self._override_daily_quota
        elif self.running and self._power_paused:
            g_mode = parse_power_guard_mode(self.v_power_guard_label.get())
            p_eval = evaluate_power_guard(g_mode, self._last_power_status, overridden_date=self._power_override_date)
            why_bat = p_eval.get("reason") or "Running on battery power"
            msg = f"🪫  Power Guard active ({why_bat}) — uploads paused until AC power returns"
            accent_c = C["warn"]
            btn_txt = "Run on Battery Today"
            btn_cmd = self._override_power_guard
        elif self.running and self.v_health.get() == "Offline":
            msg = "📡  Internet connection unavailable — waiting to resume automatically"
            accent_c = C["err"]
            btn_txt = "Check Now"
            btn_cmd = lambda: threading.Thread(target=self._network_probe, daemon=True).start()
        elif self.running and self.v_eco_mode.get() and self._eco_state == "sleeping":
            eco_ev = self._current_eco_eval()
            ram_val = self.v_ram_status.get()
            ram_txt = f"  •  {ram_val} RAM" if ram_val.endswith("MB") else ""
            msg = f"🔋  Eco Sleep (~0% CPU) — next sync in {format_eco_countdown(eco_ev['sleep_remaining_seconds'])}{ram_txt}"
            accent_c = C["accent"]
            btn_txt = "⚡ Sync Now"
            btn_cmd = self._trigger_eco_sync_now
        else:
            min_disk_mb = parse_min_free_disk_mb(self.v_min_free_disk_label.get())
            d_guard = (
                evaluate_disk_space_guard(get_disk_free_mb(self._archive_staging_dir), min_disk_mb)
                if min_disk_mb > 0
                else {"low": False}
            )
            grace_waiting = self._collect_grace_waiting() if self.running else []
            if d_guard.get("low"):
                msg = (
                    f"💾  Low staging disk space ({d_guard['free_label']} free < "
                    f"{format_min_free_disk_mb(min_disk_mb)} guard) — archive/split staging paused"
                )
                accent_c = C["warn"]
                btn_txt = "Settings →"
                btn_cmd = lambda: self._switch_tab("settings")
            elif grace_waiting:
                soonest_p, soonest_s = grace_waiting[0]
                msg = (
                    f"⏳  {len(grace_waiting)} file(s) in rename/edit grace delay "
                    f"({os.path.basename(soonest_p)} ready in {int(round(soonest_s))}s)"
                )
                accent_c = C["accent2"]
                btn_txt = "Upload Waiting Now"
                btn_cmd = self._flush_grace_waits
            elif self.running and self.v_eco_mode.get() and self._eco_state == "syncing":
                eco_ev = self._current_eco_eval()
                cap_note = (
                    f"{format_eco_countdown(eco_ev['active_remaining_seconds'])} left of {eco_ev['active_limit_minutes']}m budget"
                    if eco_ev["active_limit_minutes"] > 0
                    else "active cycle"
                )
                msg = f"⚡  Eco Sync Active — {cap_note}"
                accent_c = C["accent2"]
                btn_txt = "Sleep Now"
                btn_cmd = lambda: self._enter_eco_sleep("manual")
            elif q_sum["errors"] > 0:
                msg = f"⚠️  {q_sum['errors']:,} failed upload(s) in Activity & Queue"
                accent_c = C["warn"]
                btn_txt = "Inspect Errors →"
                btn_cmd = lambda: self._jump_to_queue_filter("Errors")
        if not msg:
            bar.grid_remove()
            return
        bar.configure(bg=C["card2"], highlightbackground=accent_c, highlightthickness=1)
        bar.grid(row=4, column=0, sticky="ew", padx=16, pady=(0, 12))
        tk.Label(bar, text=msg, font=("Segoe UI", 8, "bold"), bg=C["card2"], fg=accent_c, anchor="w").pack(side="left", padx=10, pady=6)
        if btn_txt and btn_cmd:
            self._big_btn(
                bar,
                btn_txt,
                btn_cmd,
                bg=C["tag"],
                fg=accent_c,
                padx=10,
                pady=3,
                font=("Segoe UI", 8, "bold"),
            ).pack(side="right", padx=8, pady=4)

    def _refresh_status_colors(self):
        C = self.C
        health = self.v_health.get()
        self.v_health_pill.set(f"● {health}")
        self.v_queue_pill.set(f"📋 {self.v_queue.get()}")
        self.v_speed_pill.set(f"⚡ {self.v_speed.get()}")
        if not self.running:
            clr = C["sub"]
            border_clr = C["border"]
            hero_bar_clr = C["border"]
        elif self._quiet_paused or self._quota_paused:
            clr = C["warn"]
            border_clr = C["purple"]
            hero_bar_clr = C["purple"]
        elif self.paused or self._snooze_paused or self._power_paused:
            clr = C["warn"]
            border_clr = C["warn"]
            hero_bar_clr = C["warn"]
        elif health == "Offline":
            clr = C["err"]
            border_clr = C["err"]
            hero_bar_clr = C["err"]
        elif self.v_eco_mode.get() and self._eco_state == "sleeping":
            clr = C["accent"]
            border_clr = C["accent"]
            hero_bar_clr = C["accent"]
        elif health == "Attention":
            clr = C["done"]
            border_clr = C["warn"]
            hero_bar_clr = C["warn"]
        else:
            clr = C["done"]
            border_clr = C["accent"]
            hero_bar_clr = C["accent"]
        for attr in ("_status_lbl", "_sidebar_status_dot", "_dash_status_lbl", "_dash_status_dot"):
            lbl = getattr(self, attr, None)
            try:
                if lbl and lbl.winfo_exists():
                    lbl.configure(fg=clr)
            except tk.TclError:
                pass
        hero_bar = getattr(self, "_dash_hero_accent", None)
        try:
            if hero_bar and hero_bar.winfo_exists():
                hero_bar.configure(bg=hero_bar_clr)
        except tk.TclError:
            pass
        card = getattr(self, "_dash_status_card", None)
        try:
            if card and card.winfo_exists():
                card.configure(highlightbackground=border_clr)
        except tk.TclError:
            pass
        pill = getattr(self, "_summary_pill_lbl", None)
        h_clr = C["done"] if health == "Healthy" else (C["err"] if health == "Offline" else C["warn"])
        try:
            if pill and pill.winfo_exists():
                pill.configure(fg=h_clr, highlightbackground=h_clr if health != "Healthy" else C["border"])
        except tk.TclError:
            pass
        self._sync_tray_tooltip()
        self._refresh_dashboard_context()

    def _style_entry(self, entry):
        """Attach subtle accent focus border highlights and dark-safe disabled styling to tk.Entry."""
        C = self.C
        try:
            entry.configure(
                highlightbackground=C["border"],
                highlightcolor=C["accent"],
                highlightthickness=1,
                insertbackground=C["text"],
                disabledbackground=C["card2"],
                disabledforeground=C["sub"],
                selectbackground=C["accent2"],
                selectforeground="white",
            )
            entry.bind("<FocusIn>", lambda _e, w=entry: w.configure(highlightbackground=self.C["accent"]), add="+")
            entry.bind("<FocusOut>", lambda _e, w=entry: w.configure(highlightbackground=self.C["border"]), add="+")
        except tk.TclError:
            pass
        return entry

    def _make_themed_log_box(self, parent, font=("Consolas", 9), height=None):
        """Create a flat tk.Text + themed ttk.Scrollbar log widget matching Dark/Light mode."""
        C = self.C
        wrap = tk.Frame(parent, bg=C["bg"])
        wrap.grid_rowconfigure(0, weight=1)
        wrap.grid_columnconfigure(0, weight=1)
        kw = dict(
            bg=C["bg"],
            fg=C["text"],
            font=font,
            relief="flat",
            bd=0,
            highlightthickness=0,
            state="disabled",
            wrap="word",
            padx=8,
            pady=6,
            selectbackground=C["accent2"],
            selectforeground="white",
        )
        if height is not None:
            kw["height"] = height
        txt = tk.Text(wrap, **kw)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        for tg, cl in [("done", C["done"]), ("accent2", C["accent2"]), ("warn", C["warn"]), ("err", C["err"]), ("sub", C["sub"]), ("accent", C["accent"])]:
            txt.tag_configure(tg, foreground=cl)
        return wrap, txt

    def _make_search_box(self, parent, textvariable, width=22, font=("Segoe UI", 9), icon="🔍"):
        """Create a modern framed search input with focus highlight and clear button."""
        C = self.C
        box = tk.Frame(
            parent,
            bg=C["inp"],
            highlightbackground=C["border"],
            highlightthickness=1,
        )
        ico_lbl = tk.Label(box, text=icon, font=("Segoe UI Emoji", 8), bg=C["inp"], fg=C["sub"])
        ico_lbl.pack(side="left", padx=(7, 3))
        entry = tk.Entry(
            box,
            textvariable=textvariable,
            font=font,
            bg=C["inp"],
            fg=C["text"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            insertbackground=C["text"],
            width=width,
        )
        entry.pack(side="left", fill="x", expand=True, ipady=4)
        clr_btn = tk.Label(box, text="✕", font=("Segoe UI", 8, "bold"), bg=C["inp"], fg=C["sub"], padx=6, cursor="hand2")
        clr_btn.pack(side="right")
        clr_btn.bind("<Button-1>", lambda _e: textvariable.set(""))
        clr_btn.bind("<Enter>", lambda _e: clr_btn.configure(fg=self.C["text"]))
        clr_btn.bind("<Leave>", lambda _e: clr_btn.configure(fg=self.C["sub"]))
        entry.bind("<Escape>", lambda _e: textvariable.set(""), add="+")
        entry.bind("<FocusIn>", lambda _e: box.configure(highlightbackground=self.C["accent"]), add="+")
        entry.bind("<FocusOut>", lambda _e: box.configure(highlightbackground=self.C["border"]), add="+")
        return box, entry

    def _style_option_menu(self, menu):
        """Apply active Dark/Light colors to both an OptionMenu and its popup menu."""
        C = self.C
        try:
            menu.configure(
                bg=C["tag"],
                fg=C["text"],
                activebackground=C["hover"],
                activeforeground=C["text"],
                relief="flat",
                highlightthickness=1,
                highlightbackground=C["border"],
                bd=0,
            )
            popup = menu["menu"]
            popup.configure(
                bg=C["card"],
                fg=C["text"],
                activebackground=C["active_nav"],
                activeforeground=C["accent"],
                relief="flat",
                bd=0,
            )
        except tk.TclError:
            pass
        return menu

    def _attach_tooltip(self, widget, text: str):
        ToolTip(widget, text, self.C)
        return widget

    def _dismiss_toast(self):
        if self._toast_after_id is not None:
            try:
                self.after_cancel(self._toast_after_id)
            except tk.TclError:
                pass
            self._toast_after_id = None
        frame = self._toast_frame
        self._toast_frame = None
        if frame is not None:
            try:
                if frame.winfo_exists():
                    frame.destroy()
            except tk.TclError:
                pass

    def _show_toast(
        self,
        message: str,
        kind: str = "info",
        duration_ms: int = 2800,
        action_label: str | None = None,
        action_cmd=None,
    ):
        """Show a sleek, non-intrusive floating toast pill inside the content pane."""
        try:
            content = getattr(self, "content", None)
            if not content or not content.winfo_exists():
                return
            self._dismiss_toast()
            C = self.C
            palette = {
                "done": ("✅", C["done"]),
                "info": ("ℹ️", C["accent2"]),
                "warn": ("⚠️", C["warn"]),
                "err": ("❌", C["err"]),
            }
            icon, accent_c = palette.get(kind, ("✨", C["accent"]))
            toast = tk.Frame(
                content,
                bg=C["card2"],
                highlightbackground=accent_c,
                highlightthickness=1,
            )
            stripe = tk.Frame(toast, bg=accent_c, width=4)
            stripe.pack(side="left", fill="y")
            tk.Label(
                toast,
                text=f" {icon}  {message}",
                font=("Segoe UI", 9, "bold"),
                bg=C["card2"],
                fg=C["text"],
                padx=10,
                pady=8,
            ).pack(side="left")
            if action_label and callable(action_cmd):
                act_lbl = tk.Label(
                    toast,
                    text=action_label,
                    font=("Segoe UI", 8, "bold"),
                    bg=C["tag"],
                    fg=accent_c,
                    padx=8,
                    pady=3,
                    cursor="hand2",
                )
                act_lbl.pack(side="left", padx=(0, 4))
                act_lbl.bind("<Button-1>", lambda _e: (self._dismiss_toast(), action_cmd()))
                act_lbl.bind("<Enter>", lambda _e: act_lbl.configure(bg=self.C["hover"]))
                act_lbl.bind("<Leave>", lambda _e: act_lbl.configure(bg=self.C["tag"]))
            close_lbl = tk.Label(
                toast,
                text="✕",
                font=("Segoe UI", 8, "bold"),
                bg=C["card2"],
                fg=C["sub"],
                padx=8,
                cursor="hand2",
            )
            close_lbl.pack(side="right")
            close_lbl.bind("<Button-1>", lambda _e: self._dismiss_toast())
            close_lbl.bind("<Enter>", lambda _e: close_lbl.configure(fg=self.C["text"]))
            close_lbl.bind("<Leave>", lambda _e: close_lbl.configure(fg=self.C["sub"]))
            toast.place(relx=1.0, rely=1.0, x=-18, y=-16, anchor="se")
            toast.lift()
            self._toast_frame = toast
            if duration_ms > 0:
                self._toast_after_id = self.after(int(duration_ms), self._dismiss_toast)
        except tk.TclError:
            pass

    def _rebuild(self):
        self._dismiss_toast()
        for w in self.winfo_children():
            w.destroy()
        self._build_layout()
        if self.cur_step == 8 and hasattr(self, "log_box"):
            self._repopulate_log()

    # ── Modern Big-Button helper ──────────────────────────────────────────────

    def _big_btn(self, parent, text, command, bg=None, fg=None, hover=None,
                 padx=18, pady=10, font=("Segoe UI", 10, "bold"), state="normal"):
        C = self.C
        bg = bg or C["tag"]
        fg = fg or C["text"]
        hover = hover or C["hover"]
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            font=font,
            relief="flat",
            bd=0,
            cursor="hand2",
            padx=padx,
            pady=pady,
            state=state,
        )
        btn._base_bg = bg
        btn._hover_bg = hover

        def _enter(_e, b=btn):
            if str(b["state"]) != "disabled":
                b.configure(bg=b._hover_bg)

        def _leave(_e, b=btn):
            b.configure(bg=b._base_bg)

        btn.bind("<Enter>", _enter)
        btn.bind("<Leave>", _leave)
        return btn

    # ── Layout & Single Sidebar (no duplicate top tabs) ───────────────────────

    def _build_layout(self):
        C = self.C
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.sidebar = tk.Frame(self, bg=C["sidebar"], width=232)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)
        self.sidebar.pack_propagate(False)
        self.content = tk.Frame(self, bg=C["bg"])
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.grid_propagate(False)
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)
        self._build_sidebar()
        self._render_page()

    def _build_sidebar(self):
        C = self.C
        for w in self.sidebar.winfo_children():
            w.destroy()

        tk.Frame(self.sidebar, bg=C["accent"], height=3).pack(fill="x")

        # Compact modern brand header
        top = tk.Frame(self.sidebar, bg=C["sidebar"])
        top.pack(fill="x", pady=(12, 8), padx=14)
        brand_row = tk.Frame(top, bg=C["sidebar"])
        brand_row.pack(fill="x")
        tk.Label(
            brand_row,
            text="◉",
            font=("Segoe UI", 16, "bold"),
            bg=C["sidebar"],
            fg=C["accent"],
        ).pack(side="left", padx=(0, 8))
        b_col = tk.Frame(brand_row, bg=C["sidebar"])
        b_col.pack(side="left", fill="x", expand=True)
        tk.Label(b_col, text="TelegramBackup", font=("Segoe UI", 11, "bold"), bg=C["sidebar"], fg=C["text"], anchor="w").pack(fill="x")
        tk.Label(b_col, text=f"{VERSION}  •  PC {get_machine_id()[:8]}", font=("Consolas", 8), bg=C["sidebar"], fg=C["sub"], anchor="w").pack(fill="x")

        upd = getattr(self, "_update_info", None)
        if (
            self.cur_step == 8
            and isinstance(upd, dict)
            and upd.get("update_available")
            and upd.get("latest_version") != self._skipped_update_version
        ):
            upd_pill = self._big_btn(
                top,
                f"↑  Update {upd.get('latest_version', '')} Ready",
                self._open_update_modal,
                bg=C["accent"],
                fg=C["btn_fg_dark"],
                hover=C["accent_hover"],
                padx=8,
                pady=4,
                font=("Segoe UI", 8, "bold"),
            )
            upd_pill.pack(fill="x", pady=(8, 0))
        self._sdiv()

        if self.cur_step < 8:
            for i, (num, title, icon) in enumerate(WIZARD_STEPS):
                ic = i == self.cur_step
                id_ = self.step_done[i]
                il = i > self.cur_step
                bg = C["active_nav"] if ic else C["sidebar"]
                fg = C["accent"] if ic else (C["done"] if id_ else (C["sub"] if il else C["text"]))
                dbg = C["accent"] if ic else (C["done"] if id_ else C["border"])
                dfg = C["btn_fg_dark"] if (ic or id_) else C["sub"]
                dt = "✓" if (id_ and not ic) else str(num)
                row = tk.Frame(self.sidebar, bg=bg)
                row.pack(fill="x", padx=8, pady=2)
                if not il:
                    row.configure(cursor="hand2")
                    row.bind("<Button-1>", lambda _e, x=i: self._goto(x))
                b_lbl = tk.Label(row, text=dt, width=2, font=("Segoe UI", 8, "bold"), bg=dbg, fg=dfg, pady=2)
                b_lbl.pack(side="left", padx=(8, 8), pady=5)
                t_lbl = tk.Label(row, text=f"{title}", font=("Segoe UI", 9, "bold" if ic else "normal"), bg=bg, fg=fg)
                t_lbl.pack(side="left", pady=5)
                if not il:
                    b_lbl.bind("<Button-1>", lambda _e, x=i: self._goto(x))
                    t_lbl.bind("<Button-1>", lambda _e, x=i: self._goto(x))
        else:
            nav_items = [
                ("Dashboard", "main", "▦"),
                ("Backup Sources", "folders", "◫"),
                ("Destinations", "destinations", "⇄"),
                ("File Filters", "filetypes", "⛨"),
                ("Activity & Queue", "activity", "≡"),
                ("Statistics", "stats", "◔"),
                ("Settings", "settings", "⚙"),
            ]
            for lbl, tab, icon in nav_items:
                act = self._active_tab == tab
                bg = C["active_nav"] if act else C["sidebar"]
                fg = C["accent"] if act else C["text"]
                row = tk.Frame(self.sidebar, bg=bg, cursor="hand2")
                row.pack(fill="x", padx=10, pady=2)
                stripe = tk.Frame(row, bg=C["accent"] if act else bg, width=3)
                stripe.pack(side="left", fill="y")
                ico_lbl = tk.Label(
                    row,
                    text=icon,
                    width=2,
                    font=("Segoe UI", 10, "bold"),
                    bg=bg,
                    fg=C["accent"] if act else C["sub"],
                    anchor="center",
                )
                ico_lbl.pack(side="left", padx=(8, 4), pady=5)
                text_lbl = tk.Label(
                    row,
                    text=lbl,
                    font=("Segoe UI", 9, "bold" if act else "normal"),
                    bg=bg,
                    fg=fg,
                    anchor="w",
                )
                text_lbl.pack(side="left", fill="x", expand=True, padx=(2, 4), pady=5)
                badge_var = self.v_folders_badge if tab == "folders" else (self.v_queue_badge if tab == "activity" else None)
                badge_lbl = None
                if badge_var is not None:
                    badge_lbl = tk.Label(
                        row,
                        textvariable=badge_var,
                        font=("Consolas", 8, "bold"),
                        bg=C["accent"] if tab == "activity" else C["tag"],
                        fg=C["btn_fg_dark"] if tab == "activity" else C["sub"],
                        padx=6,
                        pady=1,
                    )
                    if badge_var.get():
                        badge_lbl.pack(side="right", padx=(0, 8))
                cmd = lambda _e=None, x=tab: self._switch_tab(x)
                for w in (row, stripe, ico_lbl, text_lbl):
                    w.bind("<Button-1>", cmd)
                if badge_lbl is not None:
                    badge_lbl.bind("<Button-1>", cmd)
                if not act:
                    def _on_in(_e, r=row, s=stripe, ic_l=ico_lbl, l=text_lbl):
                        r.configure(bg=C["hover"])
                        s.configure(bg=C["accent2"])
                        ic_l.configure(bg=C["hover"], fg=C["text"])
                        l.configure(bg=C["hover"])
                    def _on_out(_e, r=row, s=stripe, ic_l=ico_lbl, l=text_lbl, ob=bg):
                        r.configure(bg=ob)
                        s.configure(bg=ob)
                        ic_l.configure(bg=ob, fg=C["sub"])
                        l.configure(bg=ob)
                    for w in (row, stripe, ico_lbl, text_lbl):
                        w.bind("<Enter>", _on_in)
                        w.bind("<Leave>", _on_out)

        # Push footer to bottom (fits 100% comfortably with zero clipping)
        spacer = tk.Frame(self.sidebar, bg=C["sidebar"])
        spacer.pack(fill="both", expand=True)

        self._sdiv()
        s_row = tk.Frame(self.sidebar, bg=C["sidebar"])
        s_row.pack(fill="x", padx=12, pady=(2, 4))
        s_clr = C["done"] if (self.running and not self.paused and not self._quiet_paused and not self._quota_paused and not self._snooze_paused) else (C["warn"] if self.running else C["sub"])
        self._sidebar_status_dot = tk.Label(s_row, text="●", font=("Segoe UI", 8, "bold"), bg=C["sidebar"], fg=s_clr)
        self._sidebar_status_dot.pack(side="left", padx=(0, 5))
        self._status_lbl = tk.Label(
            s_row,
            textvariable=self.v_status,
            font=("Segoe UI", 8, "bold"),
            bg=C["sidebar"],
            fg=s_clr,
            anchor="w",
            height=1,
        )
        self._status_lbl.pack(side="left", fill="x", expand=True)

        rw = tk.Frame(self.sidebar, bg=C["sidebar"])
        rw.pack(fill="x", padx=10, pady=(0, 6))
        for var, lbl, clr in [(self.v_uploaded, "Uploaded", C["done"]), (self.v_skipped, "Skipped", C["warn"])]:
            card = tk.Frame(rw, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            card.pack(side="left", expand=True, fill="x", padx=2)
            tk.Label(card, textvariable=var, font=("Consolas", 11, "bold"), bg=C["card"], fg=clr).pack(pady=(4, 0))
            tk.Label(card, text=lbl, font=("Segoe UI", 7), bg=C["card"], fg=C["sub"]).pack(pady=(0, 4))

        if self.cur_step == 8:
            dest_strip = tk.Frame(self.sidebar, bg=C["sidebar"])
            dest_strip.pack(fill="x", padx=10, pady=(0, 6))
            tg_on = self.v_telegram_enabled.get()
            gd_on = self.v_drive_enabled.get()
            prio_mode = parse_queue_priority(self.v_queue_priority_label.get())
            prio_short = {"fifo": "FIFO", "smallest": "Small", "largest": "Large"}.get(prio_mode, "FIFO")
            for p_txt, p_fg, p_cmd in [
                ("TG" if tg_on else "TG Off", C["accent"] if tg_on else C["sub"], lambda: self._switch_tab("destinations")),
                ("Drive" if gd_on else "Drv Off", C["accent2"] if gd_on else C["sub"], lambda: self._switch_tab("destinations")),
                (prio_short, C["purple"], self._cycle_queue_priority),
            ]:
                pill = tk.Label(
                    dest_strip,
                    text=p_txt,
                    font=("Segoe UI", 7, "bold"),
                    bg=C["tag"],
                    fg=p_fg,
                    padx=5,
                    pady=3,
                    cursor="hand2",
                )
                pill.pack(side="left", expand=True, fill="x", padx=2)
                pill.bind("<Button-1>", lambda _e, fn=p_cmd: fn())
                pill.bind("<Enter>", lambda _e, w=pill: w.configure(bg=self.C["hover"]))
                pill.bind("<Leave>", lambda _e, w=pill: w.configure(bg=self.C["tag"]))

        is_dark = self.theme_name.get() == "dark"
        if self.cur_step == 8:
            pal_btn = self._big_btn(
                self.sidebar,
                "⌘  Quick Jump   Ctrl+K",
                self._open_command_palette,
                bg=C["card"],
                fg=C["sub"],
                hover=C["hover"],
                padx=8,
                pady=5,
                font=("Segoe UI", 8, "bold"),
            )
            pal_btn.configure(highlightbackground=C["border"], highlightthickness=1)
            pal_btn.pack(fill="x", padx=12, pady=(0, 6))
        seg = tk.Frame(self.sidebar, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        seg.pack(fill="x", padx=12, pady=(0, 12))
        seg.grid_columnconfigure((0, 1), weight=1)
        for col_idx, (mode_key, mode_lbl) in enumerate([("dark", "☾  Dark"), ("light", "☀  Light")]):
            active_m = (mode_key == "dark") if is_dark else (mode_key == "light")
            m_bg = C["accent"] if active_m else C["card"]
            m_fg = C["btn_fg_dark"] if active_m else C["sub"]
            m_btn = self._big_btn(
                seg,
                mode_lbl,
                lambda mk=mode_key: self._set_theme(mk),
                bg=m_bg,
                fg=m_fg,
                hover=C["accent_hover"] if active_m else C["hover"],
                padx=4,
                pady=5,
                font=("Segoe UI", 8, "bold" if active_m else "normal"),
            )
            m_btn.grid(row=0, column=col_idx, sticky="ew", padx=2, pady=2)

    def _sdiv(self):
        tk.Frame(self.sidebar, bg=self.C["border"], height=1).pack(fill="x", padx=12, pady=5)

    def _render_page(self):
        for w in self.content.winfo_children():
            w.destroy()
        if self.cur_step == 8:
            self._page_dashboard()
        else:
            [self._p1, self._p2, self._p3, self._p4, self._p5, self._p6, self._p7, self._p8][self.cur_step]()

    def _goto(self, idx):
        self.cur_step = idx
        self._build_sidebar()
        self._render_page()

    def _goto_wizard(self):
        self.cur_step = 0
        self._build_sidebar()
        self._render_page()

    def _switch_tab(self, tab):
        self._active_tab = tab
        self._build_sidebar()
        self._render_page()

    # ── Wizard helpers ────────────────────────────────────────────────────────

    def _outer(self):
        C = self.C
        f = tk.Frame(self.content, bg=C["bg"])
        f.grid(row=0, column=0, sticky="nsew", padx=32, pady=24)
        f.grid_columnconfigure(0, weight=1)
        return f

    def _whdr(self, parent):
        C = self.C
        num, title, icon = WIZARD_STEPS[self.cur_step]
        tk.Label(parent, text=f"STEP {num} OF 8", font=("Segoe UI", 9, "bold"), bg=C["bg"], fg=C["accent"]).grid(row=0, column=0, sticky="w")
        hf = tk.Frame(parent, bg=C["bg"])
        hf.grid(row=1, column=0, sticky="w", pady=(2, 16))
        tk.Label(hf, text=icon + " ", font=("Segoe UI Emoji", 20), bg=C["bg"]).pack(side="left")
        tk.Label(hf, text=title, font=("Segoe UI", 20, "bold"), bg=C["bg"], fg=C["text"]).pack(side="left")

    def _wbox(self, parent, lines, row=0):
        C = self.C
        b = tk.Frame(parent, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        b.grid(row=row, column=0, sticky="ew", pady=(0, 12))
        for i, (icon, text) in enumerate(lines):
            r = tk.Frame(b, bg=C["card"])
            r.pack(fill="x", padx=16, pady=(10 if i == 0 else 3, 3 if i < len(lines) - 1 else 10))
            tk.Label(r, text=icon, font=("Segoe UI Emoji", 12), bg=C["card"]).pack(side="left", padx=(0, 10))
            tk.Label(r, text=text, font=("Segoe UI", 10), bg=C["card"], fg=C["text"], wraplength=580, justify="left").pack(side="left", fill="x", expand=True)

    def _wtip(self, parent, text, row=0, color=None):
        C = self.C
        color = color or C["warn"]
        f = tk.Frame(parent, bg=C["tag"], highlightbackground=color, highlightthickness=1)
        f.grid(row=row, column=0, sticky="ew", pady=(0, 10))
        tk.Label(f, text=text, font=("Segoe UI", 9), bg=C["tag"], fg=color, wraplength=620, justify="left", pady=8).pack(padx=14, anchor="w")

    def _wlink(self, parent, text, url, row=0):
        C = self.C
        self._big_btn(
            parent,
            f"🌐  {text}",
            lambda: webbrowser.open(url),
            bg=C["accent2"],
            fg="white",
            hover=C["accent2_hover"],
            padx=14,
            pady=8,
            font=("Segoe UI", 9, "bold"),
        ).grid(row=row, column=0, sticky="w", pady=(0, 10))

    def _wentry(self, parent, label, var, row=0, show="", pad_x=0):
        C = self.C
        pbg = parent.cget("bg")
        tk.Label(parent, text=label, font=("Segoe UI", 8, "bold"), bg=pbg, fg=C["sub"]).grid(
            row=row, column=0, sticky="w", padx=pad_x, pady=(8, 2)
        )
        e = tk.Entry(
            parent,
            textvariable=var,
            font=("Consolas", 10),
            bg=C["inp"],
            fg=C["text"],
            relief="flat",
            insertbackground=C["text"],
            bd=0,
            show=show,
            highlightbackground=C["border"],
            highlightthickness=1,
        )
        e.grid(row=row + 1, column=0, sticky="ew", padx=pad_x, ipady=8)
        self._style_entry(e)
        return e

    def _wfb(self, parent, row):
        C = self.C
        pbg = parent.cget("bg")
        lbl = tk.Label(parent, text="", font=("Segoe UI", 9), bg=pbg, fg=C["warn"], wraplength=600, justify="left")
        lbl.grid(row=row, column=0, sticky="w", pady=3)
        return lbl

    def _wnav(self, parent, row, back=True, next_cmd=None, next_text="Next  →"):
        C = self.C
        f = tk.Frame(parent, bg=parent.cget("bg"))
        f.grid(row=row, column=0, sticky="ew", pady=(18, 0))
        if back and self.cur_step > 0:
            self._big_btn(
                f, "← Back", lambda: self._goto(self.cur_step - 1),
                bg=C["tag"], fg=C["text"], hover=C["hover"], padx=16, pady=9, font=("Segoe UI", 10),
            ).pack(side="left")
        if next_cmd:
            self._big_btn(
                f, next_text, next_cmd,
                bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=24, pady=9, font=("Segoe UI", 10, "bold"),
            ).pack(side="right")

    # ── Wizard pages ──────────────────────────────────────────────────────────

    def _p1(self):
        b = self._outer()
        self._whdr(b)
        self._wbox(
            b,
            [
                ("1️⃣", "Open Telegram and search for @BotFather."),
                ("2️⃣", "Send /newbot — pick a name and a username ending in 'bot'."),
                ("3️⃣", "BotFather sends a TOKEN — copy it, you need it in Step 3."),
            ],
            row=2,
        )
        self._wlink(b, "Open @BotFather", "https://t.me/BotFather", row=3)
        self._wtip(b, "💡  Token looks like:  1234567890:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxx", row=4)
        tk.Checkbutton(
            b,
            text="  Enable Telegram Backup",
            variable=self.v_telegram_enabled,
            bg=self.C["bg"],
            fg=self.C["text"],
            selectcolor=self.C["tag"],
            activebackground=self.C["bg"],
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        ).grid(row=5, column=0, sticky="w", pady=(6, 0))
        tk.Label(b, text="Uncheck this if you want Google Drive only.", font=("Segoe UI", 9), bg=self.C["bg"], fg=self.C["sub"]).grid(row=6, column=0, sticky="w")
        self._wnav(b, 20, back=False, next_cmd=lambda: self._next(0), next_text="Continue  →")

    def _p2(self):
        b = self._outer()
        self._whdr(b)
        if not self.v_telegram_enabled.get():
            self._wbox(b, [("☁️", "Telegram Backup is disabled."), ("✅", "Continue to the folder and Google Drive setup.")], row=2)
            self._wnav(b, 20, next_cmd=lambda: self._next(1), next_text="Skip Telegram  →")
            return
        self._wbox(
            b,
            [
                ("1️⃣", "Open your Telegram group or channel."),
                ("2️⃣", "Tap group name → Add Members → search your bot username."),
                ("3️⃣", "For channels: make it Admin with Post Messages permission."),
                ("4️⃣", "Add @userinfobot to the group — it replies instantly with the group ID."),
            ],
            row=2,
        )
        self._wlink(b, "Open @userinfobot", "https://t.me/userinfobot", row=3)
        self._wtip(b, "💡  Group IDs are negative: -1001234567890  |  Channel: @mychannel", row=4, color=self.C["accent"])
        self._wnav(b, 20, next_cmd=lambda: self._next(1), next_text="Bot is in group  →")

    def _p3(self):
        C = self.C
        b = self._outer()
        self._whdr(b)
        if not self.v_telegram_enabled.get():
            self._wbox(b, [("☁️", "Telegram Backup is disabled."), ("✅", "No bot token is needed for Google Drive-only mode.")], row=2)
            self._wnav(b, 20, next_cmd=lambda: self._next(2), next_text="Skip Telegram  →")
            return
        self._wentry(b, "BOT TOKEN", self.v_token, row=2)
        self.fb3 = self._wfb(b, 4)
        self._big_btn(
            b,
            "🔍  Test Connection",
            lambda: self._test_telegram_token(self.fb3),
            bg=C["tag"],
            fg=C["text"],
            hover=C["hover"],
            padx=16,
            pady=8,
            font=("Segoe UI", 9, "bold"),
        ).grid(row=5, column=0, sticky="w", pady=(8, 0))
        self._wnav(b, 20, next_cmd=self._val3)

    def _test_telegram_token(self, feedback_label):
        t = self.v_token.get().strip()
        if not t:
            if feedback_label and feedback_label.winfo_exists():
                feedback_label.config(text="⚠  Paste bot token first.", fg=self.C["warn"])
            return
        if feedback_label and feedback_label.winfo_exists():
            feedback_label.config(text="⏳  Connecting to Telegram…", fg=self.C["sub"])

        async def _check():
            async with Bot(token=t) as bot:
                info = await bot.get_me()
                return f"✅  Connected as @{info.username} ({info.first_name})", True

        def run():
            loop = asyncio.new_event_loop()
            try:
                msg, ok = loop.run_until_complete(_check())
            except Exception as exc:
                msg, ok = f"❌  {exc}", False
            finally:
                loop.close()

            def _apply():
                if feedback_label and feedback_label.winfo_exists():
                    feedback_label.config(text=msg, fg=self.C["done"] if ok else self.C["err"])

            self._post_ui(_apply)

        threading.Thread(target=run, daemon=True).start()

    def _test_token(self):
        self._test_telegram_token(getattr(self, "fb3", None))

    def _val3(self):
        if not self.v_telegram_enabled.get():
            self._next(2)
            return
        if not self.v_token.get().strip():
            self.fb3.config(text="⚠  Token required.")
            return
        self._next(2)

    def _p4(self):
        C = self.C
        b = self._outer()
        self._whdr(b)
        if not self.v_telegram_enabled.get():
            self._wbox(b, [("☁️", "Telegram Backup is disabled."), ("✅", "No chat or group ID is needed for Google Drive-only mode.")], row=2)
            self._wnav(b, 20, next_cmd=lambda: self._next(3), next_text="Skip Telegram  →")
            return
        self._wentry(b, "CHAT / GROUP ID  (e.g. -1001234567890 or @channel)", self.v_chat, row=2)
        self.fb4 = self._wfb(b, 4)
        self._wtip(b, "💡  Add @userinfobot to your group — it posts the ID instantly.", row=5, color=C["accent2"])
        self._wnav(b, 20, next_cmd=self._val4)

    def _val4(self):
        if not self.v_telegram_enabled.get():
            self._next(3)
            return
        if not self.v_chat.get().strip():
            self.fb4.config(text="⚠  Chat ID required.")
            return
        self._next(3)

    def _p5(self):
        C = self.C
        b = self._outer()
        self._whdr(b)
        tk.Label(
            b,
            text="Add one or more folders. Any new file dropped in them is backed up automatically.",
            font=("Segoe UI", 10),
            bg=C["bg"],
            fg=C["sub"],
            justify="left",
        ).grid(row=2, column=0, sticky="w", pady=(0, 10))
        lf = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        lf.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        lf.grid_columnconfigure(0, weight=1)
        self._flf = lf
        self._render_folder_list(lf)
        br = tk.Frame(b, bg=C["bg"])
        br.grid(row=4, column=0, sticky="w")
        self._big_btn(
            br, "➕  Add Folder", lambda: self._add_folder_wiz(lf),
            bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=16, pady=9,
        ).pack(side="left", padx=(0, 8))
        tk.Checkbutton(
            b,
            text="  Include subfolders (recursive)",
            variable=self.v_sub,
            bg=C["bg"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["bg"],
            font=("Segoe UI", 10),
            cursor="hand2",
        ).grid(row=5, column=0, sticky="w", pady=(10, 0))
        self.fb5 = self._wfb(b, 6)
        self._wnav(b, 20, next_cmd=self._val5)

    def _render_folder_list(self, frame):
        C = self.C
        for w in frame.winfo_children():
            w.destroy()
        if not self.watch_folders:
            tk.Label(frame, text="  No folders yet. Click ➕ Add Folder.", font=("Segoe UI", 9), bg=C["card"], fg=C["sub"], pady=16).pack(anchor="w", padx=14)
            return
        for i, folder in enumerate(self.watch_folders):
            r = tk.Frame(frame, bg=C["card"])
            r.pack(fill="x", padx=12, pady=5)
            r.grid_columnconfigure(1, weight=1)
            tk.Label(r, text="📁", font=("Segoe UI Emoji", 12), bg=C["card"]).grid(row=0, column=0, padx=(0, 8))
            tk.Label(r, text=folder, font=("Consolas", 9), bg=C["card"], fg=C["text"], anchor="w", wraplength=520).grid(row=0, column=1, sticky="w")
            tk.Button(
                r, text="✕", command=lambda x=i: self._rm_folder(x, frame),
                bg=C["err"], fg="white", font=("Segoe UI", 9, "bold"), relief="flat", cursor="hand2", padx=8, pady=3,
            ).grid(row=0, column=2, padx=(8, 0))

    def _add_folder_wiz(self, frame):
        f = filedialog.askdirectory(title="Select folder to watch")
        if f and f not in self.watch_folders:
            self.watch_folders.append(f)
            self._render_folder_list(frame)

    def _rm_folder(self, idx, frame):
        if 0 <= idx < len(self.watch_folders):
            self.watch_folders.pop(idx)
            self._render_folder_list(frame)

    def _val5(self):
        if not self.watch_folders:
            self.fb5.config(text="⚠  Add at least one folder.")
            return
        self._next(4)

    def _p6(self):
        C = self.C
        b = self._outer()
        self._whdr(b)
        af = tk.Frame(b, bg=C["card"], highlightbackground=C["accent"], highlightthickness=1)
        af.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        tk.Checkbutton(
            af,
            text="  ✅  Back up ALL file types (recommended)",
            variable=self.v_all_files,
            command=self._tog6,
            bg=C["card"],
            fg=C["accent"],
            selectcolor=C["tag"],
            activebackground=C["card"],
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        ).pack(anchor="w", padx=14, pady=12)
        tk.Label(b, text="— OR — pick categories:", font=("Segoe UI", 9), bg=C["bg"], fg=C["sub"]).grid(row=3, column=0, sticky="w", pady=(0, 6))
        cf = tk.Frame(b, bg=C["bg"])
        cf.grid(row=4, column=0, sticky="ew")
        cf.grid_columnconfigure((0, 1, 2, 3), weight=1)
        self.cat_chks6 = {}
        for idx, (cat, exts) in enumerate(FILE_CATS.items()):
            ri, ci = divmod(idx, 4)
            ff = tk.Frame(cf, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            ff.grid(row=ri, column=ci, padx=4, pady=4, sticky="ew")
            chk = tk.Checkbutton(
                ff, text=cat, variable=self.v_cats[cat], bg=C["card"], fg=C["text"],
                selectcolor=C["tag"], activebackground=C["card"], font=("Segoe UI", 9, "bold"),
                cursor="hand2", command=self._unchk6,
            )
            chk.pack(anchor="w", padx=10, pady=(6, 2))
            tk.Label(ff, text=f"{len(exts)} extensions", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).pack(anchor="w", padx=22, pady=(0, 6))
            self.cat_chks6[cat] = chk
        self._tog6()
        self._wnav(b, 20, next_cmd=lambda: self._next(5))

    def _tog6(self):
        st = "disabled" if self.v_all_files.get() else "normal"
        if hasattr(self, "cat_chks6"):
            for chk in self.cat_chks6.values():
                chk.configure(state=st)

    def _unchk6(self):
        self.v_all_files.set(False)
        self._tog6()

    def _p7(self):
        C = self.C
        sf = ScrollableFrame(self.content, bg=C["bg"])
        sf.grid(row=0, column=0, sticky="nsew", padx=24, pady=18)
        b = sf.inner
        self._whdr(b)

        dest = tk.Frame(b, bg=C["card"], highlightbackground=C["accent"], highlightthickness=1)
        dest.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        dest.grid_columnconfigure(1, weight=1)
        tk.Label(dest, text="BACKUP DESTINATIONS", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).grid(row=0, column=0, columnspan=2, sticky="w", padx=14, pady=(10, 4))
        tk.Checkbutton(dest, text="  Telegram Backup", variable=self.v_telegram_enabled, bg=C["card"], fg=C["text"], selectcolor=C["tag"], activebackground=C["card"], font=("Segoe UI", 10, "bold"), cursor="hand2").grid(row=1, column=0, sticky="w", padx=14, pady=4)
        tk.Checkbutton(dest, text="  Google Drive Backup", variable=self.v_drive_enabled, command=self._toggle_destination_controls, bg=C["card"], fg=C["text"], selectcolor=C["tag"], activebackground=C["card"], font=("Segoe UI", 10, "bold"), cursor="hand2").grid(row=2, column=0, sticky="w", padx=14, pady=4)
        tk.Label(dest, text="Choose either service or enable both. New files are sent to every enabled destination.", font=("Segoe UI", 9), bg=C["card"], fg=C["sub"], wraplength=600, justify="left").grid(row=3, column=0, columnspan=2, sticky="w", padx=14, pady=(2, 10))

        drive = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        drive.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        drive.grid_columnconfigure(0, weight=1)
        tk.Label(drive, text="GOOGLE DRIVE SETUP", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 2))
        tk.Label(drive, text="Select the OAuth desktop credentials JSON downloaded from Google Cloud Console. It stays on this PC.", font=("Segoe UI", 9), bg=C["card"], fg=C["sub"], wraplength=620, justify="left").grid(row=1, column=0, sticky="w", padx=14, pady=(0, 6))
        self._wentry(drive, "GOOGLE CREDENTIALS JSON", self.v_drive_credentials, row=2, pad_x=14)
        br = tk.Frame(drive, bg=C["card"])
        br.grid(row=4, column=0, sticky="w", padx=14, pady=(8, 4))
        self._big_btn(br, "📂 Browse", self._browse_drive_credentials, bg=C["tag"], fg=C["text"], padx=12, pady=6, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
        self._big_btn(br, "🔗 Connect & Test", lambda: self._test_drive_connection(getattr(self, "fb_drive_wiz", None)), bg=C["accent2"], fg="white", hover=C["accent2_hover"], padx=12, pady=6, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(br, "➕ Create Drive Folder", self._create_drive_folder, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=12, pady=6, font=("Segoe UI", 9, "bold")).pack(side="left")
        self.fb_drive_wiz = self._wfb(drive, 5)
        self.fb_drive_wiz.grid_configure(padx=14)
        self._wentry(drive, "DRIVE FOLDER ID  (optional; leave empty for My Drive root)", self.v_drive_folder_id, row=6, pad_x=14)
        tk.Frame(drive, bg=C["card"], height=10).grid(row=8, column=0)
        self._toggle_destination_controls()

        opts = [
            (self.v_autostart, "🚀  Start with Windows", "Launches automatically on every login."),
            (self.v_bg_mode, "🔄  Run in background", "Keeps backing up after closing the window."),
            (self.v_min_tray, "🔔  Minimize to tray", "Close button hides to the system tray."),
        ]
        for i, (var, lbl, desc) in enumerate(opts):
            f = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            f.grid(row=4 + i, column=0, sticky="ew", pady=4)
            f.grid_columnconfigure(1, weight=1)
            tk.Checkbutton(f, variable=var, bg=C["card"], selectcolor=C["tag"], activebackground=C["card"], cursor="hand2").grid(row=0, column=0, padx=(14, 8), pady=10)
            inf = tk.Frame(f, bg=C["card"])
            inf.grid(row=0, column=1, sticky="ew", pady=10)
            tk.Label(inf, text=lbl, font=("Segoe UI", 10, "bold"), bg=C["card"], fg=C["text"]).pack(anchor="w")
            tk.Label(inf, text=desc, font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).pack(anchor="w")
        if not TRAY_OK:
            self._wtip(b, "⚠  Tray needs: pip install pystray pillow", row=8)
        self._wnav(b, 20, next_cmd=self._val7)

    def _current_drive_feedback(self):
        for name in ("fb_drive_wiz", "fb_drive"):
            feedback = getattr(self, name, None)
            try:
                if feedback and feedback.winfo_exists():
                    return feedback
            except tk.TclError:
                pass
        return None

    def _toggle_destination_controls(self):
        feedback = self._current_drive_feedback()
        if feedback:
            enabled = self.v_drive_enabled.get()
            state = "normal" if enabled else "disabled"
            try:
                for child in feedback.master.winfo_children():
                    if isinstance(child, (tk.Entry, tk.Button)):
                        child.configure(state=state)
                    elif isinstance(child, tk.Frame):
                        for sub in child.winfo_children():
                            if isinstance(sub, (tk.Entry, tk.Button)):
                                sub.configure(state=state)
            except tk.TclError:
                pass

    def _browse_drive_credentials(self):
        path = filedialog.askopenfilename(
            title="Select Google OAuth desktop credentials JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if path:
            self.v_drive_credentials.set(path)

    def _set_drive_feedback(self, feedback, text, color=None):
        if feedback and feedback.winfo_exists():
            feedback.config(text=text, fg=color or self.C["sub"])
        self.v_drive_status.set(text)

    def _test_drive_connection(self, feedback=None):
        if not self.v_drive_credentials.get().strip():
            self._set_drive_feedback(feedback, "⚠  Select credentials.json first.", self.C["warn"])
            return
        if not drive_available():
            self._set_drive_feedback(feedback, "⚠  " + drive_install_hint(), self.C["warn"])
            return
        self._set_drive_feedback(feedback, "⏳  Google authorization will open in your browser…", self.C["sub"])

        def run():
            try:
                client = GoogleDriveClient(self.v_drive_credentials.get().strip())
                client.test_connection()
                self.drive_client = client
                self._post_ui(self._set_drive_feedback, feedback, "✅  Google Drive connected.", self.C["done"])
            except Exception as exc:
                self._post_ui(self._set_drive_feedback, feedback, "❌  " + str(exc), self.C["err"])

        threading.Thread(target=run, daemon=True).start()

    def _create_drive_folder(self):
        if not self.v_drive_enabled.get():
            self.v_drive_enabled.set(True)
            self._toggle_destination_controls()
        if not self.v_drive_credentials.get().strip():
            self._browse_drive_credentials()
        if not self.v_drive_credentials.get().strip():
            return
        if not drive_available():
            self._set_drive_feedback(self._current_drive_feedback(), "⚠  " + drive_install_hint(), self.C["warn"])
            return
        feedback = self._current_drive_feedback()
        self._set_drive_feedback(feedback, "⏳  Connecting to Google Drive…", self.C["sub"])

        def run():
            try:
                client = self.drive_client or GoogleDriveClient(self.v_drive_credentials.get().strip())
                client.ensure_service()
                result = client.create_folder(self.v_drive_folder_name.get().strip() or "TelegramBackup")
                self.drive_client = client
                fid = result.get("id", "")
                fname = result.get("name", "TelegramBackup")
                self._post_ui(lambda: (self.v_drive_folder_id.set(fid), self._set_drive_feedback(feedback, f"✅  Folder ready: {fname}", self.C["done"])))
            except Exception as exc:
                self._post_ui(self._set_drive_feedback, feedback, "❌  " + str(exc), self.C["err"])

        threading.Thread(target=run, daemon=True).start()

    def _val7(self):
        if not self.v_telegram_enabled.get() and not self.v_drive_enabled.get():
            self.fb_drive_wiz.config(text="⚠  Enable Telegram Backup, Google Drive Backup, or both.", fg=self.C["warn"])
            return
        if self.v_telegram_enabled.get() and (not self.v_token.get().strip() or not self.v_chat.get().strip()):
            self.fb_drive_wiz.config(text="⚠  Telegram is enabled but its token or chat ID is missing.", fg=self.C["warn"])
            return
        if self.v_drive_enabled.get() and not self.v_drive_credentials.get().strip():
            self.fb_drive_wiz.config(text="⚠  Google Drive is enabled but credentials.json is missing.", fg=self.C["warn"])
            return
        self._next(6)

    def _p8(self):
        C = self.C
        b = self._outer()
        tk.Label(b, text="STEP 8 OF 8", font=("Segoe UI", 9, "bold"), bg=C["bg"], fg=C["accent"]).grid(row=0, column=0, sticky="w")
        hf = tk.Frame(b, bg=C["bg"])
        hf.grid(row=1, column=0, sticky="w", pady=(2, 14))
        tk.Label(hf, text="🚀 ", font=("Segoe UI Emoji", 20), bg=C["bg"]).pack(side="left")
        tk.Label(hf, text="Review & Launch", font=("Segoe UI", 20, "bold"), bg=C["bg"], fg=C["text"]).pack(side="left")
        card = tk.Frame(b, bg=C["card"], highlightbackground=C["accent"], highlightthickness=1)
        card.grid(row=2, column=0, sticky="ew", pady=(0, 16))
        fl = "\n".join(f"• {f}" for f in self.watch_folders) if self.watch_folders else "None"
        es = "All types" if self.v_all_files.get() else ", ".join(c for c, v in self.v_cats.items() if v.get()) or "None"
        dests = []
        if self.v_telegram_enabled.get():
            dests.append("Telegram")
        if self.v_drive_enabled.get():
            dests.append("Google Drive")
        tok_preview = self.v_token.get()[:24] + "…" if len(self.v_token.get()) > 24 else self.v_token.get()
        rows = [
            ("🖥️  Machine ID", get_machine_id()),
            ("🎯  Destinations", ", ".join(dests) or "None"),
            ("🔑  Token", tok_preview if self.v_telegram_enabled.get() else "Disabled"),
            ("💬  Chat ID", self.v_chat.get() if self.v_telegram_enabled.get() else "Disabled"),
            ("📁  Folders", fl),
            ("📂  Subfolders", "Yes" if self.v_sub.get() else "No"),
            ("🗂️  File Types", es),
            ("🚀  Autostart", "Yes" if self.v_autostart.get() else "No"),
            ("🔄  Background", "Yes" if self.v_bg_mode.get() else "No"),
            ("🔔  Tray", "Yes" if self.v_min_tray.get() else "No"),
        ]
        for i, (k, v) in enumerate(rows):
            r = tk.Frame(card, bg=C["card"])
            r.pack(fill="x", padx=16, pady=(10 if i == 0 else 3, 3 if i < len(rows) - 1 else 10))
            tk.Label(r, text=k, font=("Segoe UI", 9), bg=C["card"], fg=C["sub"], width=18, anchor="w").pack(side="left")
            tk.Label(r, text=v, font=("Consolas", 9, "bold"), bg=C["card"], fg=C["text"], wraplength=440, anchor="w", justify="left").pack(side="left", fill="x", expand=True)
        self._big_btn(
            b, "🚀  Launch TelegramBackup", self._launch,
            bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=24, pady=14, font=("Segoe UI", 12, "bold"),
        ).grid(row=3, column=0, sticky="ew")
        self._wnav(b, 20, back=True, next_cmd=None)

    # ── Dashboard Router (Single Sidebar — NO duplicate top tab bar!) ─────────

    def _toggle_destination(self, which):
        if which == "telegram":
            self.v_telegram_enabled.set(not self.v_telegram_enabled.get())
        else:
            self.v_drive_enabled.set(not self.v_drive_enabled.get())
        if not self.v_telegram_enabled.get() and not self.v_drive_enabled.get():
            if which == "telegram":
                self.v_telegram_enabled.set(True)
            else:
                self.v_drive_enabled.set(True)
            messagebox.showwarning("Backup destination", "At least one backup destination must remain enabled.")
            return
        self._save()
        if self.running:
            self._restart_backup()
        self._build_sidebar()
        self._render_page()

    def _page_dashboard(self):
        C = self.C
        tab = self._active_tab
        outer = tk.Frame(self.content, bg=C["bg"])
        outer.grid(row=0, column=0, sticky="nsew", padx=24, pady=18)
        outer.grid_columnconfigure(0, weight=1)

        if tab == "main":
            self._tab_main(outer)
        elif tab == "folders":
            self._tab_folders(outer)
        elif tab == "destinations":
            self._tab_destinations(outer)
        elif tab == "filetypes":
            self._tab_filetypes(outer)
        elif tab in ("activity", "log"):
            self._tab_activity(outer)
        elif tab == "stats":
            self._tab_stats(outer)
        elif tab == "settings":
            self._tab_settings(outer)

    def _page_header(self, parent, title, subtitle="", row=0):
        C = self.C
        hdr = tk.Frame(parent, bg=C["bg"])
        hdr.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        hdr.grid_columnconfigure(0, weight=1)
        tk.Label(hdr, text=title, font=("Segoe UI", 16, "bold"), bg=C["bg"], fg=C["text"]).grid(row=0, column=0, sticky="w")
        if subtitle:
            tk.Label(hdr, text=subtitle, font=("Segoe UI", 9), bg=C["bg"], fg=C["sub"]).grid(row=1, column=0, sticky="w", pady=(1, 0))
        return hdr

    # ── Tab: Main Dashboard ───────────────────────────────────────────────────

    def _tab_main(self, outer):
        C = self.C
        outer.grid_rowconfigure(6, weight=1, minsize=110)

        # Optional In-App Update Notification Banner (row 0, hidden when up to date)
        self._dash_update_bar = tk.Frame(outer, bg=C["card2"], highlightbackground=C["accent"], highlightthickness=1)
        self._refresh_update_banner()

        # Header + Interactive Status Pill Bar (Queue / Speed / Health Diagnostics)
        hdr = self._page_header(outer, "Dashboard", "Real-time multi-destination backup overview", row=1)
        hdr.grid_configure(pady=(0, 8))
        pill_bar = tk.Frame(hdr, bg=C["bg"])
        pill_bar.grid(row=0, column=1, rowspan=2, sticky="e")

        def _make_hdr_pill(var, cmd, fg_clr, tip):
            lbl = tk.Label(
                pill_bar,
                textvariable=var,
                font=("Segoe UI", 8, "bold"),
                bg=C["card"],
                fg=fg_clr,
                padx=10,
                pady=5,
                highlightbackground=C["border"],
                highlightthickness=1,
                cursor="hand2",
            )
            lbl.pack(side="left", padx=(6, 0))
            lbl.bind("<Button-1>", lambda _e: cmd())
            lbl.bind("<Enter>", lambda _e, w=lbl: w.configure(bg=self.C["hover"]))
            lbl.bind("<Leave>", lambda _e, w=lbl: w.configure(bg=self.C["card"]))
            self._attach_tooltip(lbl, tip)
            return lbl

        _make_hdr_pill(self.v_queue_pill, lambda: self._jump_to_queue_filter("Active"), C["accent2"], "Click to open pending queue")
        _make_hdr_pill(self.v_speed_pill, self._cycle_quick_speed, C["text"], "Live upload speed — click to cycle speed limit")
        self._summary_pill_lbl = _make_hdr_pill(
            self.v_health_pill,
            self._open_health_diagnostics,
            C["done"],
            "Click to run System Health & Readiness Diagnostics",
        )
        self._dash_health_pill = self._summary_pill_lbl

        # Hero Status + Live Progress Bar card
        status_card = tk.Frame(outer, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        self._dash_status_card = status_card
        status_card.grid(row=2, column=0, sticky="ew", pady=(0, 6))
        status_card.grid_columnconfigure(0, weight=1)

        self._dash_hero_accent = tk.Frame(status_card, bg=C["border"], height=3)
        self._dash_hero_accent.grid(row=0, column=0, sticky="ew")

        top_row = tk.Frame(status_card, bg=C["card"])
        top_row.grid(row=1, column=0, sticky="ew", padx=14, pady=(6, 2))
        top_row.grid_columnconfigure(1, weight=1)
        self._dash_status_dot = tk.Label(top_row, text="●", font=("Segoe UI", 11, "bold"), bg=C["card"], fg=C["done"] if self.running else C["sub"])
        self._dash_status_dot.grid(row=0, column=0, sticky="w", padx=(0, 6))
        self._dash_status_lbl = tk.Label(
            top_row, textvariable=self.v_status, font=("Segoe UI", 12, "bold"),
            bg=C["card"], fg=C["done"] if self.running else C["sub"], anchor="w", width=1,
        )
        self._dash_status_lbl.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        hero_badges = tk.Frame(top_row, bg=C["card"])
        hero_badges.grid(row=0, column=2, sticky="e")
        age_days = parse_max_age_days(self.v_max_age_days.get())
        if age_days > 0:
            age_b = tk.Label(
                hero_badges, text=f"≤{age_days}d", font=("Consolas", 8, "bold"),
                bg=C["tag"], fg=C["accent2"], padx=7, pady=2,
            )
            age_b.pack(side="left", padx=(0, 5))
            self._attach_tooltip(age_b, f"File Age Cutoff active: ignoring files older than {format_max_age_days(age_days)}")
        def_tid = parse_telegram_thread_id(self.v_telegram_thread_id.get())
        if def_tid is not None and self.v_telegram_enabled.get():
            tid_b = tk.Label(
                hero_badges, text=f"Topic #{def_tid}", font=("Consolas", 8, "bold"),
                bg=C["tag"], fg=C["accent"], padx=7, pady=2,
            )
            tid_b.pack(side="left", padx=(0, 5))
            self._attach_tooltip(tid_b, f"Telegram Supergroup Forum Topic #{def_tid} active")
        if self.v_split_large_files.get() and self.v_telegram_enabled.get():
            split_b = tk.Label(
                hero_badges, text=f"Split ≤{clamp_split_chunk_mb(self.v_split_chunk_mb.get())}M",
                font=("Consolas", 8, "bold"), bg=C["tag"], fg=C["purple"], padx=7, pady=2,
            )
            split_b.pack(side="left", padx=(0, 5))
            self._attach_tooltip(split_b, "Telegram Auto-Split is ON: files >50 MB are split into parts automatically")
        if self.v_drive_mirror_folders.get() and self.v_drive_enabled.get():
            mir_b = tk.Label(
                hero_badges, text="Drive Tree", font=("Consolas", 8, "bold"),
                bg=C["tag"], fg=C["accent2"], padx=7, pady=2,
            )
            mir_b.pack(side="left", padx=(0, 5))
            self._attach_tooltip(mir_b, "Google Drive Folder Mirroring is ON: watched subfolders are preserved in Drive")
        delay_s = parse_upload_delay_seconds(self.v_upload_delay_label.get())
        if delay_s > 0:
            del_b = tk.Label(
                hero_badges,
                text=f"⏳ {format_upload_delay_compact(delay_s)} delay",
                font=("Consolas", 8, "bold"),
                bg=C["tag"],
                fg=C["accent"],
                padx=7,
                pady=2,
                cursor="hand2",
            )
            del_b.pack(side="left", padx=(0, 5))
            del_b.bind("<Button-1>", lambda _e: self._cycle_upload_delay())
            self._dash_delay_badge = del_b
            self._attach_tooltip(
                del_b,
                f"New files wait {format_upload_delay(delay_s)} before uploading so you can rename or edit them freely (click to cycle)",
            )
        retry_m = parse_auto_retry_minutes(self.v_auto_retry_label.get())
        if retry_m > 0:
            ret_b = tk.Label(
                hero_badges, text=f"Retry {format_auto_retry_interval(retry_m)}",
                font=("Consolas", 8, "bold"), bg=C["tag"], fg=C["warn"], padx=7, pady=2,
            )
            ret_b.pack(side="left", padx=(0, 5))
            self._attach_tooltip(ret_b, f"Auto-retry failed uploads every {format_auto_retry_interval(retry_m)}")
        eco_on = bool(self.v_eco_mode.get())
        eco_wake_m = parse_eco_wake_minutes(self.v_eco_wake_label.get())
        eco_cap_m = parse_eco_active_minutes(self.v_eco_active_label.get())
        eco_txt = (f"Eco {eco_wake_m}m • {eco_cap_m}m" if eco_cap_m > 0 else f"Eco {eco_wake_m}m") if eco_on else "Real-Time"
        eco_b = tk.Label(
            hero_badges,
            text=eco_txt,
            font=("Consolas", 8, "bold"),
            bg=C["tag"],
            fg=C["done"] if eco_on else C["sub"],
            padx=7,
            pady=2,
            cursor="hand2",
        )
        eco_b.pack(side="left", padx=(0, 5))
        eco_b.bind("<Button-1>", lambda _e: self._toggle_eco_mode())
        self._dash_eco_badge = eco_b
        self._attach_tooltip(
            eco_b,
            f"PC-Friendly Mode: {'Eco Sleep-Cycle ON (click to switch to Real-Time)' if eco_on else 'Real-Time Watching (click to enable 30m/2m Eco Sleep-Cycle)'}",
        )
        pg_mode = parse_power_guard_mode(self.v_power_guard_label.get())
        self._last_power_status = get_windows_power_status()
        self.v_power_pill.set(self._format_power_pill_text(self._last_power_status, pg_mode))
        pwr_b = tk.Label(
            hero_badges,
            textvariable=self.v_power_pill,
            font=("Consolas", 8, "bold"),
            bg=C["tag"],
            fg=C["warn"] if self._power_paused else (C["accent2"] if pg_mode != "off" else C["sub"]),
            padx=7,
            pady=2,
            cursor="hand2",
        )
        pwr_b.pack(side="left", padx=(0, 5))
        pwr_b.bind("<Button-1>", lambda _e: self._cycle_power_guard())
        self._dash_power_badge = pwr_b
        self._attach_tooltip(
            pwr_b,
            f"AC / Battery Power Guard: {format_power_guard_mode(pg_mode)} (click to cycle mode)",
        )
        tk.Label(hero_badges, textvariable=self.v_destination, font=("Segoe UI", 8, "bold"), bg=C["tag"], fg=C["accent"], padx=8, pady=2, width=11, anchor="center").pack(side="left")

        mid_row = tk.Frame(status_card, bg=C["card"])
        mid_row.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 4))
        mid_row.grid_columnconfigure(0, weight=1)
        tk.Label(mid_row, textvariable=self.v_current, font=("Segoe UI", 9), bg=C["card"], fg=C["text"], anchor="w", width=1).grid(row=0, column=0, sticky="ew", padx=(0, 8))
        tk.Label(mid_row, textvariable=self.v_eta, font=("Consolas", 8), bg=C["card"], fg=C["sub"], width=12, anchor="e").grid(row=0, column=1, sticky="e", padx=(4, 6))
        tk.Label(mid_row, textvariable=self.v_progress_pct, font=("Consolas", 9, "bold"), bg=C["card"], fg=C["accent"], width=4, anchor="e").grid(row=0, column=2, sticky="e")

        self.dash_progress = LiveProgressBar(status_card, C, height=6)
        self.dash_progress.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 7))
        self.dash_progress.set_progress(self.current_progress)
        self._dash_context_bar = tk.Frame(status_card, bg=C["card2"])
        self._refresh_status_colors()

        # Primary Action Controls
        ctrl = tk.Frame(outer, bg=C["bg"])
        ctrl.grid(row=3, column=0, sticky="ew", pady=(0, 6))
        ctrl.grid_columnconfigure((0, 1, 2, 3), weight=1)

        self.btn_start_stop = self._big_btn(
            ctrl,
            "⏹  Stop Backup" if self.running else "▶  Start Backup",
            self._stop_backup if self.running else self._start_backup,
            bg=C["err"] if self.running else C["accent"],
            fg="white" if self.running else C["btn_fg_dark"],
            hover="#ef4444" if self.running else C["accent_hover"],
            padx=12,
            pady=6,
            font=("Segoe UI", 9, "bold"),
        )
        self.btn_start_stop.grid(row=0, column=0, sticky="ew", padx=(0, 5))

        pause_wrap = tk.Frame(ctrl, bg=C["bg"])
        pause_wrap.grid(row=0, column=1, sticky="ew", padx=5)
        pause_wrap.grid_columnconfigure(0, weight=1)
        self.btn_pause = self._big_btn(
            pause_wrap,
            "▶  Resume" if self.paused else "⏸  Pause",
            self._pause_resume,
            bg=C["warn"] if self.paused else C["card"],
            fg=C["btn_fg_dark"] if self.paused else C["text"],
            hover=C["hover"],
            padx=10,
            pady=6,
            font=("Segoe UI", 9, "bold"),
            state="normal" if self.running else "disabled",
        )
        self.btn_pause.configure(highlightbackground=C["border"], highlightthickness=1)
        self.btn_pause.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self._attach_tooltip(self.btn_pause, "Pause or resume active transfers (Ctrl+P)")

        self.btn_snooze = tk.Menubutton(
            pause_wrap,
            text="Snooze ▾",
            bg=C["warn"] if self._snooze_paused else C["card"],
            fg=C["btn_fg_dark"] if self._snooze_paused else C["text"],
            activebackground=C["hover"],
            activeforeground=C["text"],
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            bd=0,
            highlightbackground=C["border"],
            highlightthickness=1,
            padx=10,
            pady=6,
            cursor="hand2",
            direction="below",
        )
        snooze_menu = tk.Menu(
            self.btn_snooze,
            tearoff=0,
            bg=C["card"],
            fg=C["text"],
            activebackground=C["active_nav"],
            activeforeground=C["accent"],
            relief="flat",
            bd=0,
        )
        for s_lbl, s_mins in SNOOZE_CHOICES:
            snooze_menu.add_command(label=f"Snooze {s_lbl}", command=lambda m=s_mins: self._snooze_backup(m))
        snooze_menu.add_separator()
        snooze_menu.add_command(label="Resume Now", command=self._cancel_snooze)
        self.btn_snooze.configure(menu=snooze_menu)
        self.btn_snooze.grid(row=0, column=1, sticky="ns")
        self._attach_tooltip(self.btn_snooze, "Temporarily snooze uploads with automatic resume countdown")

        btn_quick = self._big_btn(
            ctrl,
            "↑  Quick Upload",
            self._quick_upload_file,
            bg=C["accent2"],
            fg="white",
            hover=C["accent2_hover"],
            padx=12,
            pady=6,
            font=("Segoe UI", 9, "bold"),
        )
        btn_quick.grid(row=0, column=2, sticky="ew", padx=5)
        self._attach_tooltip(btn_quick, "Pick one or more files to upload immediately (Ctrl+U)")

        btn_existing = self._big_btn(
            ctrl,
            "↻  Scan Existing",
            self._upload_all,
            bg=C["card"],
            fg=C["text"],
            hover=C["hover"],
            padx=12,
            pady=6,
            font=("Segoe UI", 9, "bold"),
        )
        btn_existing.configure(highlightbackground=C["border"], highlightthickness=1)
        btn_existing.grid(row=0, column=3, sticky="ew", padx=(5, 0))
        self._attach_tooltip(btn_existing, "Scan watched folders and queue unbacked files")

        # Compact KPI Stat Strip
        sc = tk.Frame(outer, bg=C["bg"])
        sc.grid(row=4, column=0, sticky="ew", pady=(0, 6))
        sc.grid_columnconfigure((0, 1, 2, 3, 4, 5), weight=1)
        stat_specs = [
            ("UPLOADED", self.v_uploaded, C["done"], lambda: self._jump_to_queue_filter("Completed"), "Click to view completed uploads in Activity & Queue"),
            ("SKIPPED", self.v_skipped, C["warn"], lambda: self._jump_to_queue_filter("Skipped"), "Click to view skipped & duplicate items"),
            ("ERRORS", self.v_err_skip, C["err"], lambda: self._jump_to_queue_filter("Errors"), "Click to inspect failed uploads"),
            ("DUPES", self.v_dup_skip, C["sub"], lambda: self._jump_to_queue_filter("Skipped"), "Click to view duplicate-skipped items"),
            ("PENDING", self.v_queue, C["accent2"], lambda: self._jump_to_queue_filter("Active"), "Click to view pending & active queue items"),
            ("TODAY DATA", self.v_today_data, C["purple"], lambda: self._switch_tab("stats"), "Click to open Statistics & 7-day breakdown"),
        ]
        for col, (lbl, var, clr, click_cmd, tip_text) in enumerate(stat_specs):
            f = tk.Frame(sc, bg=C["card"], highlightbackground=C["border"], highlightthickness=1, cursor="hand2")
            f.grid(row=0, column=col, padx=(0 if col == 0 else 5, 0), sticky="ew")
            top_bar = tk.Frame(f, bg=clr, height=2)
            top_bar.pack(fill="x")
            v_lbl = tk.Label(f, textvariable=var, font=("Consolas", 13, "bold"), bg=C["card"], fg=clr, cursor="hand2")
            v_lbl.pack(pady=(4, 0))
            t_lbl = tk.Label(f, text=lbl, font=("Segoe UI", 7, "bold"), bg=C["card"], fg=C["sub"], cursor="hand2")
            t_lbl.pack(pady=(0, 4))
            for w in (f, top_bar, v_lbl, t_lbl):
                w.bind("<Button-1>", lambda _e, cmd=click_cmd: cmd())
                w.bind("<Enter>", lambda _e, card=f, hc=clr: card.configure(highlightbackground=hc))
                w.bind("<Leave>", lambda _e, card=f: card.configure(highlightbackground=self.C["border"]))
            self._attach_tooltip(f, tip_text)

        # Middle row: Watching + Policy + Quick Tools  |  Upload Speed Graph
        mid = tk.Frame(outer, bg=C["bg"])
        mid.grid(row=5, column=0, sticky="ew", pady=(0, 6))
        mid.grid_columnconfigure(0, weight=5)
        mid.grid_columnconfigure(1, weight=6)

        left_col = tk.Frame(mid, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        watch_hdr = tk.Frame(left_col, bg=C["card"])
        watch_hdr.pack(fill="x", padx=12, pady=(6, 1))
        tk.Label(watch_hdr, text="WATCHING", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).pack(side="left")
        btn_prev = self._big_btn(
            watch_hdr, "Preview Scan", self._open_preview_scan,
            bg=C["tag"], fg=C["accent"], padx=8, pady=2, font=("Segoe UI", 8, "bold"),
        )
        btn_prev.pack(side="right")
        self._attach_tooltip(btn_prev, "Dry-run scan: see eligible, duplicate, and filtered files without uploading")
        btn_sync = self._big_btn(
            watch_hdr, "⚡ Sync Now", self._trigger_eco_sync_now,
            bg=C["tag"], fg=C["done"], padx=8, pady=2, font=("Segoe UI", 8, "bold"),
        )
        btn_sync.pack(side="right", padx=(0, 5))
        self._attach_tooltip(btn_sync, "Wake Eco Sleep cycle (or start backup) and sync pending files right now")

        sum_line = tk.Frame(left_col, bg=C["card"])
        sum_line.pack(fill="x", padx=12, pady=(0, 1))
        tk.Label(sum_line, textvariable=self.v_folders_n, font=("Segoe UI", 11, "bold"), bg=C["card"], fg=C["accent"]).pack(side="left")
        tk.Label(sum_line, text="  •  ", font=("Segoe UI", 9), bg=C["card"], fg=C["sub"]).pack(side="left")
        tk.Label(sum_line, textvariable=self.v_files_n, font=("Segoe UI", 9, "bold"), bg=C["card"], fg=C["text"]).pack(side="left")
        tk.Label(left_col, textvariable=self.v_coverage_n, font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).pack(anchor="w", padx=12, pady=(0, 2))
        self._dash_cov_bar = tk.Canvas(left_col, bg=C["prog_bg"], height=4, bd=0, highlightthickness=0)
        self._dash_cov_bar.pack(fill="x", padx=12, pady=(0, 4))
        self._dash_cov_bar.bind("<Configure>", lambda _e: self._refresh_dash_coverage_bar())
        self._attach_tooltip(self._dash_cov_bar, "Overall backup coverage across all watched folders")
        self._refresh_dash_coverage_bar()

        dest_bar = tk.Frame(left_col, bg=C["card"])
        dest_bar.pack(fill="x", padx=10, pady=(0, 4))
        tg_on = self.v_telegram_enabled.get()
        gd_on = self.v_drive_enabled.get()
        self._big_btn(
            dest_bar,
            "Telegram: " + ("ON" if tg_on else "OFF"),
            lambda: self._toggle_destination("telegram"),
            bg=C["accent"] if tg_on else C["tag"],
            fg=C["btn_fg_dark"] if tg_on else C["sub"],
            hover=C["accent_hover"] if tg_on else C["hover"],
            padx=6,
            pady=3,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left", expand=True, fill="x", padx=(0, 3))
        self._big_btn(
            dest_bar,
            "Drive: " + ("ON" if gd_on else "OFF"),
            lambda: self._toggle_destination("drive"),
            bg=C["accent2"] if gd_on else C["tag"],
            fg="white" if gd_on else C["sub"],
            hover=C["accent2_hover"] if gd_on else C["hover"],
            padx=6,
            pady=3,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left", expand=True, fill="x", padx=(3, 0))

        # Active Policy Grid (3x2)
        pol_bar = tk.Frame(left_col, bg=C["card"])
        pol_bar.pack(fill="x", padx=10, pady=(0, 4))
        pol_bar.grid_columnconfigure((0, 1, 2), weight=1)
        cur_lim_txt = format_limit(self._current_limit())
        self._dash_speed_btn = self._big_btn(
            pol_bar, f"⚡ {cur_lim_txt}", self._cycle_quick_speed,
            bg=C["tag"], fg=C["accent"] if self._current_limit() > 0 else C["text"],
            padx=4, pady=3, font=("Segoe UI", 8, "bold"),
        )
        self._dash_speed_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3), pady=(0, 3))
        self._attach_tooltip(self._dash_speed_btn, "Click to cycle speed limit")

        cur_quota_mb = self._current_quota_mb()
        self._dash_quota_btn = self._big_btn(
            pol_bar, f"Quota: {format_data_quota(cur_quota_mb)}", self._cycle_daily_quota,
            bg=C["tag"], fg=C["warn"] if cur_quota_mb > 0 else C["sub"],
            padx=4, pady=3, font=("Segoe UI", 8, "bold" if cur_quota_mb > 0 else "normal"),
        )
        self._dash_quota_btn.grid(row=0, column=1, sticky="ew", padx=2, pady=(0, 3))
        self._attach_tooltip(self._dash_quota_btn, "Click to cycle Daily Upload Quota")

        prio_mode = parse_queue_priority(self.v_queue_priority_label.get())
        prio_tag = {"fifo": "FIFO", "smallest": "Smallest", "largest": "Largest"}.get(prio_mode, "FIFO")
        self._dash_prio_btn = self._big_btn(
            pol_bar, prio_tag, self._cycle_queue_priority,
            bg=C["tag"], fg=C["purple"] if prio_mode != "fifo" else C["sub"],
            padx=4, pady=3, font=("Segoe UI", 8, "bold" if prio_mode != "fifo" else "normal"),
        )
        self._dash_prio_btn.grid(row=0, column=2, sticky="ew", padx=(3, 0), pady=(0, 3))
        self._attach_tooltip(self._dash_prio_btn, "Click to cycle queue priority order")

        qh_txt = f"Quiet {self.v_quiet_start.get()}–{self.v_quiet_end.get()}" if self.v_quiet_enabled.get() else "Quiet: Off"
        self._big_btn(
            pol_bar, qh_txt, lambda: self._switch_tab("settings"),
            bg=C["tag"], fg=C["purple"] if self.v_quiet_enabled.get() else C["sub"],
            padx=4, pady=3, font=("Segoe UI", 8),
        ).grid(row=1, column=0, sticky="ew", padx=(0, 3))
        rescan_mins = parse_rescan_interval(self.v_auto_rescan_label.get())
        rs_txt = f"Scan {format_rescan_interval(rescan_mins)}" if rescan_mins > 0 else "Rescan: Off"
        self._big_btn(
            pol_bar, rs_txt, lambda: self._switch_tab("settings"),
            bg=C["tag"], fg=C["accent2"] if rescan_mins > 0 else C["sub"],
            padx=4, pady=3, font=("Segoe UI", 8),
        ).grid(row=1, column=1, sticky="ew", padx=2)
        sched_on = self.v_sched_scan_enabled.get() and parse_hhmm(self.v_sched_scan_time.get()) is not None
        sched_txt = f"Daily {self.v_sched_scan_time.get().strip()}" if sched_on else "Daily: Off"
        sched_btn = self._big_btn(
            pol_bar, sched_txt, lambda: self._switch_tab("settings"),
            bg=C["tag"], fg=C["done"] if sched_on else C["sub"],
            padx=4, pady=3, font=("Segoe UI", 8, "bold" if sched_on else "normal"),
        )
        sched_btn.grid(row=1, column=2, sticky="ew", padx=(3, 0))
        self._attach_tooltip(sched_btn, "Daily scheduled auto-scan time — click to configure in Settings")

        # Compact Quick Tools Strip
        tools_bar = tk.Frame(left_col, bg=C["card"])
        tools_bar.pack(fill="x", padx=10, pady=(0, 6))
        self._dash_tools_bar = tools_bar
        for idx_t, (t_lbl, t_cmd, t_fg, t_tip) in enumerate([
            ("Pending", self._open_pending_explorer, C["accent"], "Inspect unbacked pending files"),
            ("Modified", self._open_modified_detector, C["warn"], "Detect tracked files modified since backup (Ctrl+M)"),
            ("Dupes", self._open_duplicate_finder, C["purple"], "Find local duplicate files"),
            ("Storage", self._open_storage_analyzer, C["accent2"], "Analyze disk footprint & >50 MB files"),
            ("Zip", self._zip_and_upload_folder, C["done"], "Compress a folder (respecting filters) & upload (Ctrl+Shift+Z)"),
        ]):
            tb = self._big_btn(
                tools_bar, t_lbl, t_cmd, bg=C["card2"], fg=t_fg, hover=C["hover"],
                padx=4, pady=3, font=("Segoe UI", 8, "bold"),
            )
            tb.pack(side="left", expand=True, fill="x", padx=(0 if idx_t == 0 else 3, 0))
            self._attach_tooltip(tb, t_tip)

        gc = tk.Frame(mid, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        gc.grid(row=0, column=1, sticky="nsew")
        gh = tk.Frame(gc, bg=C["card"])
        gh.pack(fill="x", padx=12, pady=(8, 2))
        tk.Label(gh, text="UPLOAD SPEED", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).pack(side="left")
        tk.Label(gh, textvariable=self.v_speed, font=("Consolas", 10, "bold"), bg=C["card"], fg=C["accent"]).pack(side="right")
        self.graph = SpeedGraph(gc, C, height=78)
        self.graph.pack(fill="both", expand=True, padx=10, pady=(2, 4))
        for v in self.speed_hist:
            self.graph.push(v)
        g_foot = tk.Frame(gc, bg=C["card2"])
        g_foot.pack(fill="x", padx=10, pady=(0, 6))
        tk.Label(g_foot, text="AVG", font=("Segoe UI", 7, "bold"), bg=C["card2"], fg=C["sub"]).pack(side="left", padx=(8, 3), pady=4)
        tk.Label(g_foot, textvariable=self.v_avg_speed, font=("Consolas", 8, "bold"), bg=C["card2"], fg=C["text"]).pack(side="left", padx=(0, 14), pady=4)
        tk.Label(g_foot, text="PEAK", font=("Segoe UI", 7, "bold"), bg=C["card2"], fg=C["sub"]).pack(side="left", padx=(0, 3), pady=4)
        tk.Label(g_foot, textvariable=self.v_peak_speed, font=("Consolas", 8, "bold"), bg=C["card2"], fg=C["accent2"]).pack(side="left", pady=4)
        self.v_limit_badge.set(f"Limit: {cur_lim_txt}")
        tk.Label(g_foot, textvariable=self.v_limit_badge, font=("Consolas", 8, "bold"), bg=C["card2"], fg=C["sub"]).pack(side="right", padx=(8, 8), pady=4)

        self._dash_quota_row = tk.Frame(gc, bg=C["card"])
        self._refresh_dashboard_quota_meter()

        # Live Activity Log (guaranteed visible above the fold with themed scrollbar)
        lf = tk.Frame(outer, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        lf.grid(row=6, column=0, sticky="nsew")
        lf.grid_rowconfigure(1, weight=1)
        lf.grid_columnconfigure(0, weight=1)
        lh = tk.Frame(lf, bg=C["card"])
        lh.grid(row=0, column=0, sticky="ew", padx=12, pady=(7, 4))
        tk.Label(lh, text="LIVE ACTIVITY", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).pack(side="left")
        err_only = bool(self._dash_log_errors_only.get())
        self._dash_log_err_btn = self._big_btn(
            lh,
            "Errors Only" if err_only else "All Events",
            self._toggle_dash_log_errors,
            bg=C["err"] if err_only else C["tag"],
            fg="white" if err_only else C["sub"],
            hover="#ef4444" if err_only else C["hover"],
            padx=8,
            pady=2,
            font=("Segoe UI", 8, "bold" if err_only else "normal"),
        )
        self._dash_log_err_btn.pack(side="left", padx=(10, 0))
        self._attach_tooltip(self._dash_log_err_btn, "Toggle between all live log events and warnings/errors only")
        self._big_btn(lh, "Clear", self._clear_log, bg=C["tag"], fg=C["sub"], padx=8, pady=2, font=("Segoe UI", 8)).pack(side="right")
        self._big_btn(lh, "Copy", self._copy_log, bg=C["tag"], fg=C["text"], padx=8, pady=2, font=("Segoe UI", 8)).pack(side="right", padx=(0, 5))
        self._big_btn(lh, "Full Queue →", lambda: self._switch_tab("activity"), bg=C["tag"], fg=C["accent"], padx=9, pady=2, font=("Segoe UI", 8, "bold")).pack(side="right", padx=(0, 5))
        log_wrap, self.log_box = self._make_themed_log_box(lf, font=("Consolas", 9), height=5)
        log_wrap.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))
        self._repopulate_log()

    # ── Tab: Backup Sources (Scrollable + Per-folder Pause/Explorer/Scan) ─────

    def _tab_folders(self, outer):
        C = self.C
        outer.grid_rowconfigure(2, weight=1)
        hdr = self._page_header(outer, "Backup Sources", "Manage watched folders, routing, ignore rules, and live coverage", row=0)
        btn_bar = tk.Frame(hdr, bg=C["bg"])
        btn_bar.grid(row=0, column=1, rowspan=2, sticky="e")

        tools_mb = tk.Menubutton(
            btn_bar,
            text="Tools ▾",
            bg=C["card"],
            fg=C["text"],
            activebackground=C["hover"],
            activeforeground=C["text"],
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            bd=0,
            highlightbackground=C["border"],
            highlightthickness=1,
            padx=12,
            pady=7,
            cursor="hand2",
            direction="below",
        )
        t_menu = tk.Menu(
            tools_mb, tearoff=0, bg=C["card"], fg=C["text"],
            activebackground=C["active_nav"], activeforeground=C["accent"], relief="flat", bd=0,
        )
        t_menu.add_command(label="Preview Scan (Dry Run)", command=self._open_preview_scan)
        t_menu.add_command(label="Pending Files Explorer", command=self._open_pending_explorer)
        t_menu.add_command(label="Detect Modified Files (Ctrl+M)", command=self._open_modified_detector)
        t_menu.add_command(label="Duplicate Files Finder", command=self._open_duplicate_finder)
        t_menu.add_command(label="Storage Footprint Map", command=self._open_storage_analyzer)
        tools_mb.configure(menu=t_menu)
        tools_mb.pack(side="left", padx=(0, 6))

        self._big_btn(
            btn_bar, "＋  Add Folder", self._add_folder_dash,
            bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=14, pady=7, font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 6 if self.running else 0))
        if self.running:
            self._big_btn(
                btn_bar, "↻  Restart", self._restart_backup,
                bg=C["accent2"], fg="white", hover=C["accent2_hover"], padx=12, pady=7, font=("Segoe UI", 9, "bold"),
            ).pack(side="left")

        # Sleek Search, Filter Pills & Sort Toolbar
        fbar = tk.Frame(outer, bg=C["card2"], highlightbackground=C["border"], highlightthickness=1)
        fbar.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self._folders_toolbar = fbar
        s_box, _f_entry = self._make_search_box(fbar, self._folders_search, width=22)
        s_box.pack(side="left", padx=(8, 8), pady=6)
        self._folders_filter_btns = {}
        for f_st in ("All", "Active", "Paused", "Pending", "Missing"):
            act = self._folders_status_filter.get() == f_st
            fb = self._big_btn(
                fbar,
                f_st,
                lambda st=f_st: self._set_folders_status_filter(st),
                bg=C["accent"] if act else C["tag"],
                fg=C["btn_fg_dark"] if act else C["text"],
                hover=C["accent_hover"] if act else C["hover"],
                padx=8,
                pady=3,
                font=("Segoe UI", 8, "bold" if act else "normal"),
            )
            fb.pack(side="left", padx=(0, 4), pady=6)
            self._folders_filter_btns[f_st] = fb
        sort_menu = tk.OptionMenu(
            fbar,
            self._folders_sort_mode,
            "Added Order",
            "Pending First",
            "Most Files",
            "A–Z",
            command=lambda _v: self._repopulate_folders_list(),
        )
        self._style_option_menu(sort_menu)
        sort_menu.pack(side="right", padx=(4, 8), pady=5)
        tk.Label(fbar, text="Sort:", font=("Segoe UI", 8, "bold"), bg=C["card2"], fg=C["sub"]).pack(side="right")

        sf = ScrollableFrame(outer, bg=C["bg"])
        sf.grid(row=2, column=0, sticky="nsew")
        self._folders_container = sf.inner
        if self._folders_search_trace_id:
            try:
                self._folders_search.trace_remove("write", self._folders_search_trace_id)
            except tk.TclError:
                pass
        self._folders_search_trace_id = self._folders_search.trace_add("write", lambda *_: self._repopulate_folders_list())
        self._render_folder_dash(self._folders_container)

    def _set_folders_status_filter(self, status_pill: str):
        self._folders_status_filter.set(status_pill)
        C = self.C
        for pill, btn in getattr(self, "_folders_filter_btns", {}).items():
            try:
                if not btn.winfo_exists():
                    continue
                act = pill == status_pill
                bg = C["accent"] if act else C["tag"]
                fg = C["btn_fg_dark"] if act else C["text"]
                btn.configure(bg=bg, fg=fg, font=("Segoe UI", 8, "bold" if act else "normal"))
                btn._base_bg = bg
                btn._hover_bg = C["accent_hover"] if act else C["hover"]
            except tk.TclError:
                pass
        self._repopulate_folders_list()

    def _reset_folders_filters(self):
        self._folders_search.set("")
        self._set_folders_status_filter("All")

    def _repopulate_folders_list(self):
        cont = getattr(self, "_folders_container", None)
        if cont is None:
            return
        try:
            if cont.winfo_exists():
                self._render_folder_dash(cont)
        except tk.TclError:
            pass

    def _render_folder_dash(self, frame):
        C = self.C
        for w in frame.winfo_children():
            w.destroy()
        if not self.watch_folders:
            empty = tk.Frame(frame, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            empty.grid(row=0, column=0, sticky="ew", pady=8)
            tk.Label(empty, text="No folders added yet. Click 'Add Folder' to start watching.", font=("Segoe UI", 11), bg=C["card"], fg=C["sub"], pady=32).pack()
            return

        visible_folders = filter_watch_folders(
            self.watch_folders,
            paused_set=self.paused_folders,
            coverage_map=self.folder_coverage,
            query=self._folders_search.get(),
            status_filter=self._folders_status_filter.get(),
        )
        visible_folders = sort_watch_folders(
            visible_folders,
            counts_map=self.folder_counts,
            coverage_map=self.folder_coverage,
            sort_mode=self._folders_sort_mode.get(),
        )

        sum_card = tk.Frame(frame, bg=C["card2"], highlightbackground=C["border"], highlightthickness=1)
        sum_card.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        sum_card.grid_columnconfigure(0, weight=1)
        sum_left = tk.Frame(sum_card, bg=C["card2"])
        sum_left.grid(row=0, column=0, sticky="w", padx=14, pady=8)
        showing_note = f"Showing {len(visible_folders)}/{len(self.watch_folders)}" if len(visible_folders) != len(self.watch_folders) else self.v_folders_n.get()
        tk.Label(sum_left, text=f"{showing_note}  •  {self.v_files_n.get()}", font=("Segoe UI", 10, "bold"), bg=C["card2"], fg=C["text"]).pack(side="left")
        tk.Label(sum_left, textvariable=self.v_coverage_n, font=("Segoe UI", 9, "bold"), bg=C["card2"], fg=C["accent"]).pack(side="left", padx=(12, 0))
        self._big_btn(
            sum_card, "Inspect All Pending", self._open_pending_explorer,
            bg=C["tag"], fg=C["accent"], padx=10, pady=4, font=("Segoe UI", 8, "bold"),
        ).grid(row=0, column=1, sticky="e", padx=12, pady=6)

        if not visible_folders:
            nomatch = tk.Frame(frame, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            nomatch.grid(row=1, column=0, sticky="ew", pady=8)
            tk.Label(nomatch, text="No watched folders match the active search or status filter.", font=("Segoe UI", 10), bg=C["card"], fg=C["sub"], pady=18).pack()
            self._big_btn(nomatch, "Reset Filters", self._reset_folders_filters, bg=C["tag"], fg=C["accent"], padx=12, pady=5, font=("Segoe UI", 8, "bold")).pack(pady=(0, 18))
            return

        for i, folder in enumerate(visible_folders, start=1):
            is_paused = folder in self.paused_folders
            exists = os.path.isdir(folder)
            accent_c = C["warn"] if is_paused else (C["done"] if exists else C["err"])
            card = tk.Frame(
                frame,
                bg=C["card"],
                highlightbackground=C["warn"] if is_paused else (C["border"] if exists else C["err"]),
                highlightthickness=1,
            )
            card.grid(row=i, column=0, sticky="ew", pady=5)
            card.grid_columnconfigure(0, weight=1)

            tk.Frame(card, bg=accent_c, height=3).grid(row=0, column=0, sticky="ew")

            # Row 1: Full readable folder path + status badge
            r1 = tk.Frame(card, bg=C["card"])
            r1.grid(row=1, column=0, sticky="ew", padx=14, pady=(10, 2))
            r1.grid_columnconfigure(0, weight=1)
            tk.Label(r1, text=folder, font=("Consolas", 10, "bold"), bg=C["card"], fg=C["text"], anchor="w", width=1).grid(row=0, column=0, sticky="ew", padx=(0, 10))
            st_txt = "Paused" if is_paused else ("Active" if exists else "Folder missing")
            tk.Label(r1, text=f"●  {st_txt}", font=("Segoe UI", 8, "bold"), bg=C["tag"], fg=accent_c, padx=8, pady=2).grid(row=0, column=1, sticky="e")

            # Row 2: Metadata, rules/topic badges, and coverage meter
            fc_val = self.folder_counts.get(folder)
            fc_txt = f"{fc_val:,} files" if isinstance(fc_val, int) else "Counting…"
            cov = self.folder_coverage.get(folder)
            meta = tk.Frame(card, bg=C["card"])
            meta.grid(row=2, column=0, sticky="ew", padx=14, pady=(2, 4))
            tk.Label(meta, text=fc_txt, font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).pack(side="left")
            if isinstance(cov, dict) and exists:
                elig = cov.get("eligible_files", 0)
                backed = cov.get("backed_up_files", 0)
                pend = cov.get("pending_files", 0)
                pct = float(cov.get("coverage_pct", 0.0))
                if elig > 0:
                    cov_txt = f"  •  {backed:,}/{elig:,} backed up ({pct:.0f}%)" + (f" • {pend:,} pending" if pend else "")
                    cov_clr = C["done"] if pend == 0 else C["accent2"]
                else:
                    cov_txt = "  •  0 eligible files"
                    cov_clr = C["sub"]
                tk.Label(meta, text=cov_txt, font=("Segoe UI", 8, "bold"), bg=C["card"], fg=cov_clr).pack(side="left")
            f_tid = parse_telegram_thread_id(self.folder_threads.get(folder))
            if f_tid is not None:
                tk.Label(meta, text=f"Topic #{f_tid}", font=("Consolas", 8, "bold"), bg=C["tag"], fg=C["accent"], padx=6, pady=1).pack(side="left", padx=(8, 0))
            f_rules = parse_ignore_patterns(self.folder_ignore_patterns.get(folder, []))
            if f_rules:
                tk.Label(meta, text=f"{len(f_rules)} ignore rule{'s' if len(f_rules) != 1 else ''}", font=("Consolas", 8, "bold"), bg=C["tag"], fg=C["purple"], padx=6, pady=1).pack(side="left", padx=(6, 0))

            if isinstance(cov, dict) and exists:
                elig = cov.get("eligible_files", 0)
                pend = cov.get("pending_files", 0)
                pct = float(cov.get("coverage_pct", 0.0))
                cov_bar = tk.Canvas(card, bg=C["prog_bg"], height=5, bd=0, highlightthickness=0)
                cov_bar.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 8))
                fill_clr = C["done"] if (elig > 0 and pend == 0) else (C["accent2"] if elig > 0 else C["border"])
                ratio = max(0.0, min(1.0, pct / 100.0)) if elig > 0 else 0.0
                cov_bar.bind(
                    "<Configure>",
                    lambda e, m=cov_bar, r=ratio, fc=fill_clr, tc=C["prog_bg"]: draw_capsule_bar(
                        m, r, tc, fc, width=e.width, height=e.height
                    ),
                )

            # Row 3: Clean full-width action toolbar (never squeezes folder path!)
            actions = tk.Frame(card, bg=C["card2"])
            actions.grid(row=4, column=0, sticky="ew", padx=10, pady=(0, 10))
            dest_mode = normalize_folder_dest_mode(self.folder_destinations.get(folder, "both"))
            f_tg, f_gd = resolve_folder_route(
                folder,
                self.folder_destinations,
                tg_enabled=self.v_telegram_enabled.get(),
                drive_enabled=self.v_drive_enabled.get(),
            )
            dest_fg = C["warn"] if (not f_tg and not f_gd) else (C["accent"] if dest_mode == "telegram" else (C["accent2"] if dest_mode == "drive" else C["text"]))
            dest_btn = self._big_btn(
                actions,
                format_folder_dest_label(dest_mode),
                lambda f=folder: self._cycle_folder_dest(f),
                bg=C["tag"], fg=dest_fg, padx=10, pady=5, font=("Segoe UI", 8, "bold"),
            )
            dest_btn.pack(side="left", padx=(6, 4), pady=5)
            self._attach_tooltip(dest_btn, "Click to cycle destination: TG + Drive → Telegram Only → Drive Only")
            rules_btn = self._big_btn(
                actions,
                "⚙ Rules",
                lambda f=folder: self._open_folder_rules(f),
                bg=C["tag"], fg=C["purple"] if (f_rules or f_tid is not None) else C["text"],
                padx=10, pady=5, font=("Segoe UI", 8, "bold" if (f_rules or f_tid is not None) else "normal"),
            )
            rules_btn.pack(side="left", padx=4, pady=5)
            self._attach_tooltip(rules_btn, "Configure folder ignore patterns, Telegram Topic ID, and routing")
            pend_n = int(cov.get("pending_files", 0)) if isinstance(cov, dict) else 0
            pend_lbl = f"Pending ({pend_n:,})" if pend_n > 0 else "Pending"
            self._big_btn(
                actions, pend_lbl,
                lambda f=folder: self._open_pending_explorer([f], title=f"Pending Files — {os.path.basename(f) or f}"),
                bg=C["tag"], fg=C["accent"] if pend_n > 0 else C["text"],
                padx=10, pady=5, font=("Segoe UI", 8, "bold" if pend_n > 0 else "normal"),
            ).pack(side="left", padx=4, pady=5)
            self._big_btn(
                actions, "▶ Resume" if is_paused else "⏸ Pause",
                lambda f=folder: self._toggle_folder_pause(f),
                bg=C["warn"] if is_paused else C["tag"],
                fg=C["btn_fg_dark"] if is_paused else C["text"],
                padx=10, pady=5, font=("Segoe UI", 8, "bold"),
            ).pack(side="left", padx=4, pady=5)
            self._big_btn(
                actions, "Explorer",
                lambda f=folder: self._open_folder_explorer(f),
                bg=C["tag"], fg=C["text"], padx=10, pady=5, font=("Segoe UI", 8),
            ).pack(side="left", padx=4, pady=5)
            self._big_btn(
                actions, "✕",
                lambda f=folder: self._rm_folder_dash(self.watch_folders.index(f)) if f in self.watch_folders else None,
                bg=C["tag"], fg=C["err"], padx=10, pady=5, font=("Segoe UI", 8, "bold"),
            ).pack(side="right", padx=(4, 6), pady=5)
            self._big_btn(
                actions, "↻ Scan",
                lambda f=folder: self._scan_single_folder(f),
                bg=C["accent2"], fg="white", hover=C["accent2_hover"], padx=12, pady=5, font=("Segoe UI", 8, "bold"),
            ).pack(side="right", padx=4, pady=5)

    def _add_folder_dash(self):
        f = filedialog.askdirectory(title="Select folder to watch")
        if f and f not in self.watch_folders:
            self.watch_folders.append(f)
            self._save()
            self._update_fc_async()
            if self._active_tab == "folders" and hasattr(self, "_folders_container") and self._folders_container.winfo_exists():
                self._render_folder_dash(self._folders_container)
            if self.running:
                self._restart_backup()

    def _rm_folder_dash(self, idx):
        if 0 <= idx < len(self.watch_folders):
            removed = self.watch_folders.pop(idx)
            self.paused_folders.discard(removed)
            self.folder_destinations.pop(removed, None)
            self.folder_ignore_patterns.pop(removed, None)
            self.folder_threads.pop(removed, None)
            self.folder_counts.pop(removed, None)
            self.folder_coverage.pop(removed, None)
            self._save()
            self._update_fc_async()
            if self._active_tab == "folders" and hasattr(self, "_folders_container") and self._folders_container.winfo_exists():
                self._render_folder_dash(self._folders_container)

    def _open_folder_rules(self, folder: str):
        """Open a sleek modal for per-folder destination, Telegram Topic ID, and ignore rules."""
        if not folder:
            return
        prev = getattr(self, "_last_folder_rules_dlg", None)
        if prev is not None:
            try:
                if prev.winfo_exists():
                    prev.destroy()
            except tk.TclError:
                pass
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title(f"Folder Rules — {os.path.basename(folder) or folder}")
        dlg.geometry("580x450")
        dlg.minsize(500, 390)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 10))
        tk.Label(hdr, text="⚙️  Folder Rules & Routing", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).pack(anchor="w")
        tk.Label(hdr, text=folder, font=("Consolas", 8), bg=C["bg"], fg=C["sub"]).pack(anchor="w", pady=(2, 0))

        card = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        card.pack(fill="both", expand=True, padx=20, pady=(0, 12))
        card.grid_columnconfigure(0, weight=1)
        tk.Frame(card, bg=C["purple"], height=3).grid(row=0, column=0, sticky="ew")

        # 1. Destination Route
        tk.Label(card, text="DESTINATION ROUTE", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent"]).grid(row=1, column=0, sticky="w", padx=16, pady=(12, 4))
        cur_dest = normalize_folder_dest_mode(self.folder_destinations.get(folder, "both"))
        v_dest = tk.StringVar(value=cur_dest)
        dest_row = tk.Frame(card, bg=C["card"])
        dest_row.grid(row=2, column=0, sticky="w", padx=16, pady=(0, 10))
        for m_val, m_lbl in [("both", "📡+☁️ TG + Drive"), ("telegram", "📡 Telegram Only"), ("drive", "☁️ Drive Only")]:
            tk.Radiobutton(
                dest_row,
                text=f" {m_lbl}",
                variable=v_dest,
                value=m_val,
                bg=C["card"],
                fg=C["text"],
                selectcolor=C["tag"],
                activebackground=C["card"],
                font=("Segoe UI", 9, "bold"),
                cursor="hand2",
            ).pack(side="left", padx=(0, 14))

        # 2. Telegram Forum Topic / Thread ID override
        tk.Label(card, text="TELEGRAM TOPIC / THREAD ID OVERRIDE (OPTIONAL)", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent2"]).grid(row=3, column=0, sticky="w", padx=16, pady=(4, 2))
        tk.Label(card, text="Leave empty to use default Telegram settings. Accepts numeric ID (e.g. 42) or t.me/c/.../42 link.", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).grid(row=4, column=0, sticky="w", padx=16, pady=(0, 4))
        v_tid = tk.StringVar(value=format_telegram_thread_id(self.folder_threads.get(folder, "")))
        self._style_entry(tk.Entry(card, textvariable=v_tid, font=("Consolas", 10), bg=C["inp"], fg=C["text"], relief="flat")).grid(row=5, column=0, sticky="ew", padx=16, ipady=6)

        # 3. Folder-Specific Ignore Patterns
        tk.Label(card, text="FOLDER-SPECIFIC IGNORE PATTERNS (COMMA-SEPARATED GLOBS)", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["purple"]).grid(row=6, column=0, sticky="w", padx=16, pady=(12, 2))
        tk.Label(card, text="Applied in addition to global Smart Ignore & File Filters only inside this folder.", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).grid(row=7, column=0, sticky="w", padx=16, pady=(0, 4))
        v_ign = tk.StringVar(value=", ".join(parse_ignore_patterns(self.folder_ignore_patterns.get(folder, []))))
        self._style_entry(tk.Entry(card, textvariable=v_ign, font=("Consolas", 10), bg=C["inp"], fg=C["text"], relief="flat")).grid(row=8, column=0, sticky="ew", padx=16, ipady=6)

        pre_row = tk.Frame(card, bg=C["card"])
        pre_row.grid(row=9, column=0, sticky="w", padx=16, pady=(8, 12))
        tk.Label(pre_row, text="Presets:", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).pack(side="left", padx=(0, 6))
        for p_name, p_pats in FOLDER_RULE_PRESETS.items():
            self._big_btn(
                pre_row,
                f"+ {p_name}",
                lambda ps=p_pats: v_ign.set(", ".join(merge_ignore_patterns(v_ign.get(), ps))),
                bg=C["tag"],
                fg=C["accent"],
                padx=8,
                pady=3,
                font=("Segoe UI", 8, "bold"),
            ).pack(side="left", padx=(0, 4))
        self._big_btn(pre_row, "Clear", lambda: v_ign.set(""), bg=C["tag"], fg=C["sub"], padx=8, pady=3, font=("Segoe UI", 8)).pack(side="left", padx=(4, 0))

        def _save_rules():
            mode = normalize_folder_dest_mode(v_dest.get())
            if mode == "both":
                self.folder_destinations.pop(folder, None)
            else:
                self.folder_destinations[folder] = mode
            tid_raw = v_tid.get().strip()
            tid_parsed = parse_telegram_thread_id(tid_raw)
            if tid_raw and tid_parsed is None:
                messagebox.showwarning("Invalid Topic ID", "Enter a positive numeric Topic ID (e.g. 42) or a valid t.me topic link.", parent=dlg)
                return
            if tid_parsed is not None:
                self.folder_threads[folder] = str(tid_parsed)
            else:
                self.folder_threads.pop(folder, None)
            pats = parse_ignore_patterns(v_ign.get())
            if pats:
                self.folder_ignore_patterns[folder] = pats
            else:
                self.folder_ignore_patterns.pop(folder, None)
            self._save()
            self._update_fc_async()
            if self._active_tab == "folders" and hasattr(self, "_folders_container") and self._folders_container.winfo_exists():
                self._render_folder_dash(self._folders_container)
            if self.running:
                self._restart_backup()
            self._show_toast(f"Saved rules for {os.path.basename(folder) or folder}", "done")
            dlg.destroy()

        foot = tk.Frame(dlg, bg=C["bg"])
        foot.pack(fill="x", padx=20, pady=(0, 14))
        self._big_btn(foot, "Cancel", dlg.destroy, bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9)).pack(side="right", padx=(8, 0))
        self._big_btn(foot, "💾  Save Folder Rules", _save_rules, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=16, pady=8, font=("Segoe UI", 9, "bold")).pack(side="right")

        dlg._rules_dest_var = v_dest
        dlg._rules_tid_var = v_tid
        dlg._rules_ign_var = v_ign
        dlg._rules_save = _save_rules
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self._last_folder_rules_dlg = dlg

    def _cycle_folder_dest(self, folder: str):
        cur = normalize_folder_dest_mode(self.folder_destinations.get(folder, "both"))
        nxt = FOLDER_DEST_MODES[(FOLDER_DEST_MODES.index(cur) + 1) % len(FOLDER_DEST_MODES)]
        if nxt == "both":
            self.folder_destinations.pop(folder, None)
        else:
            self.folder_destinations[folder] = nxt
        self._save()
        lbl = format_folder_dest_label(nxt)
        self._log(f"🎯  Destination for '{os.path.basename(folder) or folder}' set to {lbl}", "accent2")
        self._show_toast(f"{os.path.basename(folder) or folder}: {lbl}", "info")
        self._update_fc_async()
        if self._active_tab == "folders" and hasattr(self, "_folders_container") and self._folders_container.winfo_exists():
            self._render_folder_dash(self._folders_container)
        if self.running:
            self._restart_backup()

    def _toggle_folder_pause(self, folder):
        if folder in self.paused_folders:
            self.paused_folders.discard(folder)
            self._log(f"▶  Resumed watching folder: {folder}", "done")
        else:
            self.paused_folders.add(folder)
            self._log(f"⏸  Paused watching folder: {folder}", "warn")
        self._save()
        if self._active_tab == "folders" and hasattr(self, "_folders_container") and self._folders_container.winfo_exists():
            self._render_folder_dash(self._folders_container)

    def _open_folder_explorer(self, folder):
        if not open_in_explorer(folder):
            messagebox.showwarning("Folder not found", f"Could not open:\n{folder}")

    def _scan_single_folder(self, folder):
        if not self.running:
            self._log("⚠  Start backup first before scanning a folder.", "warn")
            messagebox.showinfo("Backup stopped", "Start backup first to scan and upload files.")
            return
        if not os.path.isdir(folder):
            self._log(f"⚠  Folder does not exist: {folder}", "warn")
            return
        self._scan_folders_async([folder], label=os.path.basename(folder) or folder)

    # ── Tab: Destinations ─────────────────────────────────────────────────────

    def _tab_destinations(self, outer):
        C = self.C
        outer.grid_rowconfigure(1, weight=1)
        self._page_header(outer, "Destinations", "Enable Telegram, Google Drive, or both simultaneously", row=0)
        sf = ScrollableFrame(outer, bg=C["bg"])
        sf.grid(row=1, column=0, sticky="nsew")
        body = sf.inner

        holder = tk.Frame(body, bg=C["bg"])
        holder.grid(row=0, column=0, sticky="ew")
        holder.grid_columnconfigure((0, 1), weight=1)
        snap = self.stats.snapshot()
        by_dest = snap["data"].get("by_destination", {})
        split_on = bool(self.v_split_large_files.get())
        chunk_mb = clamp_split_chunk_mb(self.v_split_chunk_mb.get())
        mirror_on = bool(self.v_drive_mirror_folders.get())
        tg_cap_txt = f"Auto-Split ≤{chunk_mb} MB / part • HTTPX pool" if split_on else "50 MB / file • HTTPX pool"
        gd_cap_txt = "Unlimited size • 4 MB chunks • Folder tree" if mirror_on else "Unlimited size • 4 MB chunks"
        cards = [
            (
                "Telegram Backup", "telegram", "Telegram", self.v_telegram_enabled, C["accent"],
                "Bot API with persistent HTTPX pooling, live streaming progress, HTML captions, and optional >50 MB auto-split.",
                tg_cap_txt,
            ),
            (
                "Google Drive Backup", "drive", "Google Drive", self.v_drive_enabled, C["accent2"],
                "Local desktop OAuth with adaptive 4 MB resumable chunks, unlimited file sizes, and optional folder mirroring.",
                gd_cap_txt,
            ),
        ]
        for col, (title, which, dest_key, var, color, desc, cap_txt) in enumerate(cards):
            card = tk.Frame(holder, bg=C["card"], highlightbackground=color if var.get() else C["border"], highlightthickness=1)
            card.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 6, 6 if col == 0 else 0))
            card.grid_columnconfigure(0, weight=1)
            tk.Frame(card, bg=color if var.get() else C["border"], height=3).grid(row=0, column=0, sticky="ew")
            top_hdr = tk.Frame(card, bg=C["card"])
            top_hdr.grid(row=1, column=0, sticky="ew", padx=14, pady=(12, 4))
            top_hdr.grid_columnconfigure(0, weight=1)
            tk.Label(top_hdr, text=title, font=("Segoe UI", 12, "bold"), bg=C["card"], fg=C["text"]).grid(row=0, column=0, sticky="w")
            configured = (which == "telegram" and bool(self.v_token.get().strip() and self.v_chat.get().strip())) or (which == "drive" and bool(self.v_drive_credentials.get().strip()))
            status = "Connected" if (var.get() and configured) else ("Disabled" if not var.get() else "Setup required")
            st_clr = C["done"] if status == "Connected" else (C["sub"] if status == "Disabled" else C["warn"])
            tk.Label(
                top_hdr, text="●  " + status, font=("Segoe UI", 8, "bold"),
                bg=C["tag"], fg=st_clr, padx=8, pady=2,
            ).grid(row=0, column=1, sticky="e")

            tk.Label(card, text=cap_txt, font=("Consolas", 8, "bold"), bg=C["card"], fg=color, anchor="w").grid(row=2, column=0, sticky="ew", padx=14)
            tk.Label(card, text=desc, font=("Segoe UI", 9), wraplength=340, justify="left", anchor="w", bg=C["card"], fg=C["sub"]).grid(row=3, column=0, sticky="ew", padx=14, pady=(6, 12))

            dest_bucket = by_dest.get(dest_key, {}) if isinstance(by_dest, dict) else {}
            dest_up = int(dest_bucket.get("uploaded", 0) or 0)
            dest_bytes = int(dest_bucket.get("bytes", 0) or 0)
            dest_errs = int(dest_bucket.get("errors", 0) or 0)
            dest_pending = self._destination_queue(which)
            rel_pct = (dest_up / max(1, dest_up + dest_errs)) * 100.0 if (dest_up + dest_errs) > 0 else 100.0
            metrics_row = tk.Frame(card, bg=C["card"])
            metrics_row.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 12))
            metrics_row.grid_columnconfigure((0, 1, 2, 3), weight=1)
            for m_col, (m_lbl, m_val, m_clr) in enumerate([
                ("UPLOADED", f"{dest_up:,}", C["done"]),
                ("DATA SENT", format_bytes(dest_bytes), color),
                ("PENDING", f"{dest_pending:,}", C["warn"] if dest_pending else C["text"]),
                ("RELIABILITY", f"{rel_pct:.0f}%", C["done"] if rel_pct >= 95 else C["warn"]),
            ]):
                m_box = tk.Frame(metrics_row, bg=C["card2"])
                m_box.grid(row=0, column=m_col, sticky="ew", padx=(0 if m_col == 0 else 3, 0 if m_col == 3 else 3))
                tk.Label(m_box, text=m_val, font=("Consolas", 10, "bold"), bg=C["card2"], fg=m_clr).pack(pady=(6, 1))
                tk.Label(m_box, text=m_lbl, font=("Segoe UI", 7, "bold"), bg=C["card2"], fg=C["sub"]).pack(pady=(0, 6))

            btn_row = tk.Frame(card, bg=C["card"])
            btn_row.grid(row=5, column=0, sticky="w", padx=14, pady=(0, 14))
            self._big_btn(
                btn_row, "Disable" if var.get() else "Enable",
                lambda x=which: self._toggle_destination(x),
                bg=color if var.get() else C["tag"],
                fg=C["btn_fg_dark"] if (var.get() and which == "telegram") else ("white" if var.get() else C["text"]),
                padx=14, pady=7, font=("Segoe UI", 9, "bold"),
            ).pack(side="left", padx=(0, 8))
            self._big_btn(
                btn_row, "Configure", lambda: self._switch_tab("settings"),
                bg=C["tag"], fg=C["text"], padx=12, pady=7, font=("Segoe UI", 9),
            ).pack(side="left")

        # Large-File Auto-Split & Recovery Bar (zero text clipping!)
        split_card = tk.Frame(body, bg=C["card"], highlightbackground=C["purple"] if split_on else C["border"], highlightthickness=1)
        split_card.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        split_card.grid_columnconfigure(0, weight=1)
        tk.Frame(split_card, bg=C["purple"] if split_on else C["border"], height=3).grid(row=0, column=0, columnspan=2, sticky="ew")
        sc_left = tk.Frame(split_card, bg=C["card"])
        sc_left.grid(row=1, column=0, sticky="ew", padx=14, pady=12)
        tk.Label(
            sc_left,
            text=f"Telegram Large-File Auto-Split  •  {'ON' if split_on else 'OFF'} ({chunk_mb} MB parts)",
            font=("Segoe UI", 10, "bold"), bg=C["card"], fg=C["purple"] if split_on else C["text"], anchor="w",
        ).pack(fill="x", anchor="w")
        tk.Label(
            sc_left,
            text="Splits files over 50 MB into .part001/.part002 chunks for Telegram so large videos and archives never get skipped.",
            font=("Segoe UI", 8), bg=C["card"], fg=C["sub"], wraplength=480, justify="left", anchor="w",
        ).pack(fill="x", anchor="w", pady=(3, 0))
        sc_btns = tk.Frame(split_card, bg=C["card"])
        sc_btns.grid(row=1, column=1, sticky="e", padx=14, pady=12)
        self._big_btn(
            sc_btns, "Disable Auto-Split" if split_on else "Enable Auto-Split",
            self._toggle_split_large_files,
            bg=C["purple"] if split_on else C["tag"], fg="white" if split_on else C["text"],
            padx=12, pady=7, font=("Segoe UI", 8, "bold"),
        ).pack(side="left", padx=(0, 6))
        self._big_btn(
            sc_btns, "Reassemble Parts…", self._open_split_reassembler,
            bg=C["tag"], fg=C["accent"], padx=12, pady=7, font=("Segoe UI", 8, "bold"),
        ).pack(side="left")

        # Google Drive Folder Hierarchy Mirroring Bar
        mir_card = tk.Frame(body, bg=C["card"], highlightbackground=C["accent2"] if mirror_on else C["border"], highlightthickness=1)
        mir_card.grid(row=2, column=0, sticky="ew", pady=(10, 12))
        mir_card.grid_columnconfigure(0, weight=1)
        tk.Frame(mir_card, bg=C["accent2"] if mirror_on else C["border"], height=3).grid(row=0, column=0, columnspan=2, sticky="ew")
        mc_left = tk.Frame(mir_card, bg=C["card"])
        mc_left.grid(row=1, column=0, sticky="ew", padx=14, pady=12)
        tk.Label(
            mc_left,
            text=f"Google Drive Folder Mirroring  •  {'ON' if mirror_on else 'OFF'}",
            font=("Segoe UI", 10, "bold"), bg=C["card"], fg=C["accent2"] if mirror_on else C["text"], anchor="w",
        ).pack(fill="x", anchor="w")
        tk.Label(
            mc_left,
            text="Preserves watched folder names and nested subfolders inside Google Drive instead of uploading everything flat.",
            font=("Segoe UI", 8), bg=C["card"], fg=C["sub"], wraplength=540, justify="left", anchor="w",
        ).pack(fill="x", anchor="w", pady=(3, 0))
        mc_btns = tk.Frame(mir_card, bg=C["card"])
        mc_btns.grid(row=1, column=1, sticky="e", padx=14, pady=12)
        self._big_btn(
            mc_btns, "Disable Mirroring" if mirror_on else "Enable Mirroring",
            self._toggle_drive_mirror_folders,
            bg=C["accent2"] if mirror_on else C["tag"], fg="white" if mirror_on else C["text"],
            padx=12, pady=7, font=("Segoe UI", 8, "bold"),
        ).pack(side="left")

    def _destination_queue(self, which):
        target = "Telegram" if which == "telegram" else "Google Drive"
        return sum(
            1 for item in self.queue_items.values()
            if item.get("destination") == target and item.get("status") in {"Waiting", "Uploading", "Retrying", "Paused"}
        )

    # ── Tab: File Filters (Scrollable + Smart Ignore + Custom + Size + Modified)

    def _tab_filetypes(self, outer):
        C = self.C
        outer.grid_rowconfigure(1, weight=1)
        hdr = self._page_header(outer, "File Filters & Smart Ignore", "Control which files are watched, ignored, or filtered by size", row=0)
        flt_btns = tk.Frame(hdr, bg=C["bg"])
        flt_btns.grid(row=0, column=1, rowspan=2, sticky="e")
        self._big_btn(
            flt_btns, "🔎  Preview Matches", self._open_preview_scan,
            bg=C["tag"], fg=C["text"], hover=C["hover"], padx=14, pady=9, font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 6))
        self._big_btn(
            flt_btns, "💾  Save Filters", self._apply_filters,
            bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=18, pady=9, font=("Segoe UI", 10, "bold"),
        ).pack(side="left")

        sf = ScrollableFrame(outer, bg=C["bg"])
        sf.grid(row=1, column=0, sticky="nsew")
        b = sf.inner

        # All types toggle
        af = tk.Frame(b, bg=C["card"], highlightbackground=C["accent"], highlightthickness=1)
        af.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        tk.Frame(af, bg=C["accent"], height=3).pack(fill="x")
        tk.Checkbutton(
            af, text="  ✅  Back up ALL file types", variable=self.v_all_files, command=self._tog_dash,
            bg=C["card"], fg=C["accent"], selectcolor=C["tag"], activebackground=C["card"],
            font=("Segoe UI", 11, "bold"), cursor="hand2",
        ).pack(anchor="w", padx=14, pady=12)

        # Category grid
        cf = tk.Frame(b, bg=C["bg"])
        cf.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        cf.grid_columnconfigure((0, 1, 2, 3), weight=1)
        self.cat_chks_d = {}
        for idx, (cat, exts) in enumerate(FILE_CATS.items()):
            ri, ci = divmod(idx, 4)
            ff = tk.Frame(cf, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            ff.grid(row=ri, column=ci, padx=4, pady=4, sticky="ew")
            chk = tk.Checkbutton(
                ff, text=cat, variable=self.v_cats[cat], bg=C["card"], fg=C["text"],
                selectcolor=C["tag"], activebackground=C["card"], font=("Segoe UI", 9, "bold"),
                cursor="hand2", command=self._unchk_d,
            )
            chk.pack(anchor="w", padx=10, pady=(8, 2))
            tk.Label(ff, text=", ".join(exts[:4]) + ("…" if len(exts) > 4 else ""), font=("Consolas", 8), bg=C["card"], fg=C["sub"]).pack(anchor="w", padx=12, pady=(0, 8))
            self.cat_chks_d[cat] = chk

        # Custom Included Extensions card
        ext_card = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        ext_card.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        ext_card.grid_columnconfigure(0, weight=1)
        tk.Frame(ext_card, bg=C["accent2"], height=3).grid(row=0, column=0, sticky="ew")
        tk.Label(ext_card, text="CUSTOM INCLUDED EXTENSIONS (WHEN 'ALL FILE TYPES' IS UNCHECKED)", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent2"]).grid(row=1, column=0, sticky="w", padx=14, pady=(10, 2))
        tk.Label(ext_card, text="Add extra extensions alongside selected categories (e.g. .md, .psd, .yml, .epub, .heic):", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).grid(row=2, column=0, sticky="w", padx=14, pady=(0, 6))
        self._custom_exts_entry = self._style_entry(tk.Entry(
            ext_card,
            textvariable=self.v_custom_exts,
            font=("Consolas", 10),
            bg=C["inp"],
            fg=C["text"],
            relief="flat",
            bd=0,
        ))
        self._custom_exts_entry.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 12), ipady=7)
        if self._custom_exts_trace_id:
            try:
                self.v_custom_exts.trace_remove("write", self._custom_exts_trace_id)
            except tk.TclError:
                pass
        self._custom_exts_trace_id = self.v_custom_exts.trace_add("write", lambda *_: self._update_filter_test())
        self._tog_dash()

        # Smart Ignore & Custom Patterns card
        ign = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        ign.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        ign.grid_columnconfigure(0, weight=1)
        tk.Frame(ign, bg=C["purple"], height=3).grid(row=0, column=0, sticky="ew")
        tk.Label(ign, text="SMART IGNORE & CUSTOM PATTERNS", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["purple"]).grid(row=1, column=0, sticky="w", padx=14, pady=(10, 4))
        tk.Checkbutton(
            ign,
            text="  Smart Ignore — auto-skip ~$*, *.tmp, *.part, *.crdownload, Thumbs.db, desktop.ini, .DS_Store",
            variable=self.v_smart_ignore,
            bg=C["card"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["card"],
            font=("Segoe UI", 9, "bold"),
            wraplength=680,
            justify="left",
            cursor="hand2",
        ).grid(row=2, column=0, sticky="w", padx=14, pady=(2, 6))
        self._wentry(ign, "CUSTOM IGNORE PATTERNS (comma-separated globs, e.g. *.log, *.bak, node_modules/*)", self.v_ignore_patterns, row=3, pad_x=14)
        preset_row = tk.Frame(ign, bg=C["card"])
        preset_row.grid(row=5, column=0, sticky="w", padx=14, pady=(4, 12))
        tk.Label(preset_row, text="Quick presets:", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).pack(side="left", padx=(0, 6))
        for p_name in IGNORE_PRESETS:
            b_pre = self._big_btn(
                preset_row,
                f"+ {p_name}",
                lambda n=p_name: self._add_ignore_preset(n),
                bg=C["tag"],
                fg=C["accent"],
                padx=9,
                pady=4,
                font=("Segoe UI", 8, "bold"),
            )
            b_pre.pack(side="left", padx=(0, 5))
            self._attach_tooltip(b_pre, "Add: " + ", ".join(IGNORE_PRESETS[p_name]))
        self._big_btn(
            preset_row,
            "Clear",
            self._clear_ignore_patterns,
            bg=C["tag"],
            fg=C["sub"],
            padx=9,
            pady=4,
            font=("Segoe UI", 8),
        ).pack(side="left", padx=(4, 0))

        # Size, Age Cutoff & Modified watch card
        adv = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        adv.grid(row=4, column=0, sticky="ew", pady=(0, 10))
        adv.grid_columnconfigure((0, 1), weight=1)
        tk.Frame(adv, bg=C["warn"], height=3).grid(row=0, column=0, columnspan=2, sticky="ew")
        tk.Label(adv, text="FILE SIZE, AGE CUTOFF & CHANGE DETECTION", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["warn"]).grid(row=1, column=0, columnspan=2, sticky="w", padx=14, pady=(10, 6))

        sz_row = tk.Frame(adv, bg=C["card"])
        sz_row.grid(row=2, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 8))
        tk.Label(sz_row, text="Min file size (KB, 0 = off):", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).pack(side="left")
        self._style_entry(tk.Entry(sz_row, textvariable=self.v_min_size_kb, font=("Consolas", 10), bg=C["inp"], fg=C["text"], relief="flat", width=10)).pack(side="left", padx=(6, 20), ipady=4)
        tk.Label(sz_row, text="Max file size (MB, 0 = off):", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).pack(side="left")
        self._style_entry(tk.Entry(sz_row, textvariable=self.v_max_size_mb, font=("Consolas", 10), bg=C["inp"], fg=C["text"], relief="flat", width=10)).pack(side="left", padx=(6, 0), ipady=4)

        age_row = tk.Frame(adv, bg=C["card"])
        age_row.grid(row=3, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 8))
        tk.Label(age_row, text="Max file age (days, 0 = all):", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).pack(side="left")
        self._style_entry(tk.Entry(age_row, textvariable=self.v_max_age_days, font=("Consolas", 10), bg=C["inp"], fg=C["text"], relief="flat", width=8)).pack(side="left", padx=(6, 12), ipady=4)
        for a_days in MAX_AGE_PRESETS:
            a_lbl = "Off" if a_days == 0 else (f"{a_days}d" if a_days < 365 else "1y")
            a_btn = self._big_btn(
                age_row,
                a_lbl,
                lambda d=a_days: self._set_max_age_preset(d),
                bg=C["tag"],
                fg=C["accent2"] if a_days > 0 else C["sub"],
                padx=8,
                pady=3,
                font=("Segoe UI", 8, "bold"),
            )
            a_btn.pack(side="left", padx=(0, 4))
            self._attach_tooltip(a_btn, "Keep all file ages" if a_days == 0 else f"Only back up files modified within the last {format_max_age_days(a_days)}")

        tk.Checkbutton(
            adv,
            text="  Re-upload modified files (watch on_modified events in addition to new & atomic-saved files)",
            variable=self.v_watch_modified,
            bg=C["card"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["card"],
            font=("Segoe UI", 9),
            wraplength=680,
            justify="left",
            cursor="hand2",
        ).grid(row=4, column=0, columnspan=2, sticky="w", padx=14, pady=(4, 12))

        # Live Filter Rule Tester card
        tst = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        tst.grid(row=5, column=0, sticky="ew", pady=(0, 12))
        tst.grid_columnconfigure(0, weight=1)
        tk.Frame(tst, bg=C["done"], height=3).grid(row=0, column=0, sticky="ew")
        tk.Label(tst, text="🧪 LIVE FILTER RULE TESTER", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["done"]).grid(row=1, column=0, sticky="w", padx=14, pady=(10, 2))
        tk.Label(tst, text="Type any filename or relative path below to test your active extension, Smart Ignore, and custom glob rules:", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).grid(row=2, column=0, sticky="w", padx=14, pady=(0, 6))
        t_box, _test_entry = self._make_search_box(tst, self._filter_test_input, width=40, font=("Consolas", 10), icon="🧪")
        t_box.grid(row=3, column=0, sticky="ew", padx=14)
        self._filter_test_result_lbl = tk.Label(tst, text="Enter a filename (e.g. ~$draft.docx, build/app.log, report.pdf)", font=("Segoe UI", 9, "bold"), bg=C["card"], fg=C["sub"], anchor="w")
        self._filter_test_result_lbl.grid(row=4, column=0, sticky="w", padx=14, pady=(6, 12))
        if self._filter_test_trace_id:
            try:
                self._filter_test_input.trace_remove("write", self._filter_test_trace_id)
            except tk.TclError:
                pass
        self._filter_test_trace_id = self._filter_test_input.trace_add("write", lambda *_: self._update_filter_test())
        self._update_filter_test()

    def _set_max_age_preset(self, days: int):
        d = parse_max_age_days(days)
        self.v_max_age_days.set(str(d))
        self._update_filter_test()
        self._show_toast(
            "File age cutoff disabled" if d <= 0 else f"Age cutoff set to {format_max_age_days(d)} — click Save Filters",
            "info",
        )

    def _update_filter_test(self):
        lbl = getattr(self, "_filter_test_result_lbl", None)
        try:
            if not lbl or not lbl.winfo_exists():
                return
        except tk.TclError:
            return
        sample = self._filter_test_input.get().strip()
        if not sample:
            lbl.configure(text="Enter a filename (e.g. ~$draft.docx, build/app.log, report.pdf)", fg=self.C["sub"])
            return
        ok, msg = self._build_file_filter().explain(sample)
        lbl.configure(text=("✅  " if ok else "🚫  ") + msg, fg=self.C["done"] if ok else self.C["warn"])

    def _add_ignore_preset(self, preset_name: str):
        patterns = IGNORE_PRESETS.get(preset_name, [])
        if not patterns:
            return
        merged = merge_ignore_patterns(self.v_ignore_patterns.get(), patterns)
        self.v_ignore_patterns.set(", ".join(merged))
        self._update_filter_test()
        self._log(f"🛡️  Added '{preset_name}' ignore preset ({len(patterns)} rules). Click Save Filters to apply.", "accent2")
        self._show_toast(f"Added '{preset_name}' preset — click Save Filters", "info")

    def _clear_ignore_patterns(self):
        self.v_ignore_patterns.set("")
        self._update_filter_test()

    def _apply_filters(self):
        self._save()
        self._log("🗂️  File filters & Smart Ignore saved.", "done")
        self._show_toast("File filters saved", "done")
        if self.running:
            self._restart_backup()

    def _tog_dash(self):
        st = "disabled" if self.v_all_files.get() else "normal"
        if hasattr(self, "cat_chks_d"):
            for chk in self.cat_chks_d.values():
                chk.configure(state=st)
        ext_entry = getattr(self, "_custom_exts_entry", None)
        if ext_entry is not None:
            try:
                if ext_entry.winfo_exists():
                    ext_entry.configure(state=st)
            except tk.TclError:
                pass
        self._update_filter_test()

    def _unchk_d(self):
        self.v_all_files.set(False)
        self._tog_dash()

    def _jump_to_queue_filter(self, status_pill: str):
        self._queue_status_filter.set(status_pill)
        self._switch_tab("activity")

    # ── Tab: Activity & Queue (Live Progress Bar + Sort + Diagnostics) ────────

    def _tab_activity(self, outer):
        C = self.C
        outer.grid_rowconfigure(3, weight=2)
        outer.grid_rowconfigure(7, weight=1)
        self._page_header(outer, "Activity & Queue", "Inspect active uploads, sort & filter queue items, view error details, and search logs", row=0)

        # Current Upload + Live Progress bar + ETA
        current = tk.Frame(outer, bg=C["card"], highlightbackground=C["accent"], highlightthickness=1)
        current.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        current.grid_columnconfigure(0, weight=1)
        tk.Frame(current, bg=C["accent"], height=3).grid(row=0, column=0, sticky="ew")
        c_top = tk.Frame(current, bg=C["card"])
        c_top.grid(row=1, column=0, sticky="ew", padx=14, pady=(10, 4))
        c_top.grid_columnconfigure(0, weight=1)
        tk.Label(c_top, textvariable=self.v_current, font=("Segoe UI", 11, "bold"), bg=C["card"], fg=C["text"], anchor="w", width=1).grid(row=0, column=0, sticky="ew", padx=(0, 8))
        tk.Label(c_top, textvariable=self.v_eta, font=("Consolas", 9), bg=C["card"], fg=C["sub"], width=12, anchor="e").grid(row=0, column=1, sticky="e", padx=(4, 6))
        tk.Label(c_top, textvariable=self.v_progress_pct, font=("Consolas", 10, "bold"), bg=C["card"], fg=C["accent"], width=4, anchor="e").grid(row=0, column=2, sticky="e", padx=(2, 10))
        tk.Label(c_top, textvariable=self.v_destination, font=("Segoe UI", 9, "bold"), bg=C["tag"], fg=C["accent2"], padx=8, pady=2, width=12, anchor="center").grid(row=0, column=3, sticky="e")
        self.act_progress = LiveProgressBar(current, C, height=8)
        self.act_progress.grid(row=2, column=0, sticky="ew", padx=14, pady=(2, 10))
        self.act_progress.set_progress(self.current_progress)

        # Queue Search + Destination Filter + Status Filter Pills + Live Summary
        qbar = tk.Frame(outer, bg=C["bg"])
        qbar.grid(row=2, column=0, sticky="ew", pady=(0, 6))
        q_box, q_entry = self._make_search_box(qbar, self._queue_search, width=15)
        q_box.pack(side="left", padx=(0, 6))
        self._queue_search_entry = q_entry
        dest_om = tk.OptionMenu(
            qbar,
            self._queue_dest_filter,
            "All Destinations",
            "Telegram",
            "Google Drive",
            command=lambda _v: self._repopulate_queue(),
        )
        self._style_option_menu(dest_om)
        dest_om.pack(side="left", padx=(0, 6))
        self._queue_filter_btns = {}
        cur_f = self._queue_status_filter.get()
        for pill in ("All", "Active", "Completed", "Errors", "Skipped"):
            active_pill = pill == cur_f
            b = self._big_btn(
                qbar,
                pill,
                lambda p=pill: self._set_queue_status_filter(p),
                bg=C["accent"] if active_pill else C["tag"],
                fg=C["btn_fg_dark"] if active_pill else C["text"],
                hover=C["accent_hover"] if active_pill else C["hover"],
                padx=7,
                pady=4,
                font=("Segoe UI", 8, "bold" if active_pill else "normal"),
            )
            b.pack(side="left", padx=2)
            self._queue_filter_btns[pill] = b
        tk.Label(qbar, textvariable=self._queue_summary_var, font=("Consolas", 8), bg=C["bg"], fg=C["sub"]).pack(side="right", padx=(6, 0))

        # Queue Treeview (with sortable headers + empty-state overlay)
        frame = tk.Frame(outer, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        frame.grid(row=3, column=0, sticky="nsew")
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)
        cols = ("file", "size", "source", "destination", "status", "progress", "retry")
        self.queue_tree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="extended")
        self._queue_col_heads = {"file": "File", "size": "Size", "source": "Source", "destination": "Destination", "status": "Status", "progress": "Progress", "retry": "Retries"}
        widths = {"file": 170, "size": 62, "source": 116, "destination": 102, "status": 80, "progress": 134, "retry": 56}
        for col in cols:
            self.queue_tree.heading(col, text=self._queue_heading_text(col), command=lambda c=col: self._sort_queue_column(c))
            self.queue_tree.column(
                col,
                width=widths[col],
                minwidth=48,
                stretch=col in {"file", "source"},
                anchor="w",
            )
        self.queue_tree.grid(row=0, column=0, sticky="nsew")
        self._configure_queue_tags()
        self.queue_tree.bind("<Double-1>", lambda _e: self._open_selected_queue_folder())
        self.queue_tree.bind("<Button-3>", self._on_queue_right_click)
        self.queue_tree.bind("<<TreeviewSelect>>", self._on_queue_select)
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.queue_tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.queue_tree.configure(yscrollcommand=sb.set)

        self._queue_empty_overlay = tk.Frame(frame, bg=C["card"], highlightbackground=C["border"], highlightthickness=1, padx=24, pady=16)
        self._queue_empty_title_var = tk.StringVar(value="Queue is empty")
        self._queue_empty_sub_var = tk.StringVar(value="New, modified, or scanned files will appear here with live progress.")
        tk.Label(self._queue_empty_overlay, text="≡", font=("Segoe UI", 22, "bold"), bg=C["card"], fg=C["accent"]).pack()
        tk.Label(self._queue_empty_overlay, textvariable=self._queue_empty_title_var, font=("Segoe UI", 11, "bold"), bg=C["card"], fg=C["text"]).pack(pady=(4, 2))
        tk.Label(self._queue_empty_overlay, textvariable=self._queue_empty_sub_var, font=("Segoe UI", 9), bg=C["card"], fg=C["sub"]).pack()
        self._queue_reset_btn = self._big_btn(
            self._queue_empty_overlay,
            "Reset Filters",
            self._reset_queue_filters,
            bg=C["accent"],
            fg=C["btn_fg_dark"],
            hover=C["accent_hover"],
            padx=12,
            pady=5,
            font=("Segoe UI", 8, "bold"),
        )

        # Selected-item Diagnostic Detail Strip
        det_bar = tk.Frame(outer, bg=C["card2"], highlightbackground=C["border"], highlightthickness=1)
        det_bar.grid(row=4, column=0, sticky="ew", pady=(4, 0))
        tk.Label(det_bar, textvariable=self._queue_detail_var, font=("Consolas", 8), bg=C["card2"], fg=C["sub"], anchor="w", padx=10, pady=5).pack(fill="x")

        # Action bar including Retry All Failed (fits cleanly on one row with zero clipping)
        controls = tk.Frame(outer, bg=C["bg"])
        controls.grid(row=5, column=0, sticky="ew", pady=(8, 0))
        self._big_btn(controls, "↻  Retry Failed", self._retry_all_failed, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=12, pady=6, font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 6))
        for text, cmd in [
            ("Retry Selected", self._retry_selected),
            ("Remove", self._remove_selected),
            ("Clear Done", lambda: self._clear_queue_by_status("Completed")),
            ("Clear Failed", lambda: self._clear_queue_by_status("Error")),
            ("Clear All", self._clear_all_activity),
        ]:
            self._big_btn(controls, text, cmd, bg=C["tag"], fg=C["text"], padx=10, pady=6, font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 5))
        self._big_btn(controls, "Export CSV", self._export_queue_csv_ui, bg=C["tag"], fg=C["accent2"], padx=10, pady=6, font=("Segoe UI", 8, "bold")).pack(side="right")

        # Log filter bar
        log_head = tk.Frame(outer, bg=C["bg"])
        log_head.grid(row=6, column=0, sticky="ew", pady=(10, 4))
        tk.Label(log_head, text="Activity Log", font=("Segoe UI", 10, "bold"), bg=C["bg"], fg=C["text"]).pack(side="left")
        l_box, _l_entry = self._make_search_box(log_head, self._log_search, width=18)
        l_box.pack(side="left", padx=(10, 8))
        om = tk.OptionMenu(log_head, self._log_filter, "All", "Info", "Success", "Warning", "Error", command=lambda _v: self._repopulate_log())
        self._style_option_menu(om)
        om.pack(side="left")
        self._big_btn(log_head, "Copy", self._copy_log, bg=C["tag"], fg=C["text"], padx=9, pady=4, font=("Segoe UI", 8)).pack(side="right", padx=(4, 0))
        self._big_btn(log_head, "Export .txt", self._export_log, bg=C["tag"], fg=C["text"], padx=9, pady=4, font=("Segoe UI", 8)).pack(side="right", padx=(4, 0))
        self._big_btn(log_head, "Clear", self._clear_log, bg=C["tag"], fg=C["text"], padx=9, pady=4, font=("Segoe UI", 8)).pack(side="right", padx=(4, 0))

        log_frame = tk.Frame(outer, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        log_frame.grid(row=7, column=0, sticky="nsew")
        log_frame.grid_rowconfigure(0, weight=1)
        log_frame.grid_columnconfigure(0, weight=1)
        log_wrap, self.log_box = self._make_themed_log_box(log_frame, font=("Consolas", 8), height=6)
        log_wrap.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        if self._log_search_trace_id:
            try:
                self._log_search.trace_remove("write", self._log_search_trace_id)
            except tk.TclError:
                pass
        self._log_search_trace_id = self._log_search.trace_add("write", lambda *_: self._repopulate_log())
        if self._queue_search_trace_id:
            try:
                self._queue_search.trace_remove("write", self._queue_search_trace_id)
            except tk.TclError:
                pass
        self._queue_search_trace_id = self._queue_search.trace_add("write", lambda *_: self._repopulate_queue())
        self._repopulate_queue()
        self._repopulate_log()

    def _queue_heading_text(self, col: str) -> str:
        base = getattr(self, "_queue_col_heads", {}).get(col, col.title())
        if self._queue_sort_col == col:
            return f"{base} {'▼' if self._queue_sort_desc else '▲'}"
        return base

    def _sort_queue_column(self, col: str):
        if self._queue_sort_col == col:
            self._queue_sort_desc = not self._queue_sort_desc
        else:
            self._queue_sort_col = col
            self._queue_sort_desc = col in {"size", "progress", "retry"}
        tree = getattr(self, "queue_tree", None)
        if tree and tree.winfo_exists():
            for c in getattr(self, "_queue_col_heads", {}):
                tree.heading(c, text=self._queue_heading_text(c))
        self._repopulate_queue()

    def _on_queue_select(self, _event=None):
        tree = getattr(self, "queue_tree", None)
        if not tree or not tree.selection():
            return
        item = self.queue_items.get(tree.selection()[0])
        if not item:
            return
        name = os.path.basename(item.get("path", ""))
        dest = item.get("destination", "")
        status = item.get("status", "")
        ts = item.get("updated_at", "")
        detail = item.get("detail", "")
        parts = [f"{name}", format_bytes(item.get("size", 0)), dest, status]
        if ts:
            parts.append(ts)
        if detail:
            parts.append(detail)
        self._queue_detail_var.set("  •  ".join(parts))

    def _set_queue_status_filter(self, status_pill: str):
        self._queue_status_filter.set(status_pill)
        C = self.C
        for pill, btn in getattr(self, "_queue_filter_btns", {}).items():
            try:
                if not btn.winfo_exists():
                    continue
                act = pill == status_pill
                bg = C["accent"] if act else C["tag"]
                fg = C["btn_fg_dark"] if act else C["text"]
                btn.configure(bg=bg, fg=fg, font=("Segoe UI", 8, "bold" if act else "normal"))
                btn._base_bg = bg
                btn._hover_bg = C["accent_hover"] if act else C["hover"]
            except tk.TclError:
                pass
        self._repopulate_queue()

    # ── Tab: Statistics (Scrollable + 7-Day Chart + Category Breakdown) ───────

    def _tab_stats(self, outer):
        C = self.C
        outer.grid_rowconfigure(1, weight=1)
        hdr = self._page_header(outer, "Statistics", "Daily, session, 7-day trend, and file-category breakdown", row=0)
        s_btns = tk.Frame(hdr, bg=C["bg"])
        s_btns.grid(row=0, column=1, rowspan=2, sticky="e")
        self._big_btn(
            s_btns, "📄  Audit Report", self._open_backup_report,
            bg=C["tag"], fg=C["accent2"], hover=C["hover"], padx=14, pady=9, font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 8))
        self._big_btn(
            s_btns, "📊  Export CSV", self._export_stats_csv_ui,
            bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=16, pady=9, font=("Segoe UI", 10, "bold"),
        ).pack(side="left")

        sf = ScrollableFrame(outer, bg=C["bg"])
        sf.grid(row=1, column=0, sticky="nsew")
        b = sf.inner

        snap = self.stats.snapshot()
        today = snap["data"].get("today", {})
        session = snap["session"]
        all_time = snap["data"].get("all_time", {})

        # Compact 3-column KPI deck (Today / Current Session / All Time) so charts stay above the fold
        kpi_deck = tk.Frame(b, bg=C["bg"])
        kpi_deck.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        kpi_deck.grid_columnconfigure((0, 1, 2), weight=1, uniform="kpi")
        sections = [("TODAY", today, C["accent"]), ("CURRENT SESSION", session, C["accent2"]), ("ALL TIME", all_time, C["purple"])]
        for idx, (title, bucket, accent_c) in enumerate(sections):
            card = tk.Frame(kpi_deck, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            card.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 5, 0 if idx == 2 else 5))
            card.grid_columnconfigure((0, 1), weight=1, uniform=f"m{idx}")
            tk.Frame(card, bg=accent_c, height=3).grid(row=0, column=0, columnspan=2, sticky="ew")
            tk.Label(card, text=title, font=("Segoe UI", 8, "bold"), bg=C["card"], fg=accent_c).grid(row=1, column=0, columnspan=2, sticky="w", padx=12, pady=(8, 6))
            metrics = [
                ("Uploaded", f"{bucket.get('uploaded', 0):,}", C["done"]),
                ("Total Data", format_bytes(bucket.get("bytes", 0)), C["text"]),
                ("Errors", f"{bucket.get('errors', 0):,}", C["err"]),
                ("Skipped", f"{bucket.get('skipped', 0):,}", C["warn"]),
            ]
            for m_i, (m_lbl, m_val, m_clr) in enumerate(metrics):
                mr, mc = divmod(m_i, 2)
                box = tk.Frame(card, bg=C["card2"])
                box.grid(
                    row=2 + mr,
                    column=mc,
                    sticky="ew",
                    padx=(12 if mc == 0 else 4, 4 if mc == 0 else 12),
                    pady=(0, 6 if mr == 0 else 10),
                )
                tk.Label(box, text=m_val, font=("Consolas", 12, "bold"), bg=C["card2"], fg=m_clr).pack(pady=(6, 1))
                tk.Label(box, text=m_lbl, font=("Segoe UI", 7), bg=C["card2"], fg=C["sub"]).pack(pady=(0, 6))

        q_info = evaluate_daily_quota(
            today.get("bytes", 0),
            self._current_quota_mb(),
            overridden_date=self._quota_override_date,
        )
        if q_info["enabled"]:
            q_card = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            q_card.grid(row=1, column=0, sticky="ew", pady=(0, 8))
            q_card.grid_columnconfigure(0, weight=1)
            q_hdr = tk.Frame(q_card, bg=C["card"])
            q_hdr.grid(row=0, column=0, sticky="ew", padx=14, pady=(8, 4))
            st_note = "Overridden today" if q_info["overridden"] else ("Reached" if q_info["reached"] else f"{format_bytes(q_info['remaining_bytes'])} left")
            tk.Label(q_hdr, text=f"DAILY QUOTA  ({format_data_quota(q_info['quota_mb'])})", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["purple"]).pack(side="left")
            tk.Label(q_hdr, text=f"{format_bytes(q_info['used_bytes'])} / {format_data_quota(q_info['quota_mb'])} ({q_info['pct'] * 100:.0f}%)  •  {st_note}", font=("Consolas", 8, "bold"), bg=C["card"], fg=C["warn"] if q_info["paused"] else C["sub"]).pack(side="right")
            qm = tk.Canvas(q_card, bg=C["prog_bg"], height=6, bd=0, highlightthickness=0)
            qm.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))
            q_clr = C["err"] if q_info["paused"] else (C["warn"] if q_info["pct"] >= 0.8 else C["purple"])
            qm.bind("<Configure>", lambda e, c=qm, p=q_info["pct"], fc=q_clr, tc=C["prog_bg"]: draw_capsule_bar(c, p, tc, fc, width=e.width, height=e.height))

        # 2-column visual analytics row: 7-Day Chart + File Category Breakdown
        analytics = tk.Frame(b, bg=C["bg"])
        analytics.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        analytics.grid_columnconfigure(0, weight=1)
        analytics.grid_columnconfigure(1, weight=1)

        trend_card = tk.Frame(analytics, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        trend_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        trend_card.grid_columnconfigure(0, weight=1)
        tk.Frame(trend_card, bg=C["accent"], height=3).grid(row=0, column=0, sticky="ew")
        trend_hdr = tk.Frame(trend_card, bg=C["card"])
        trend_hdr.grid(row=1, column=0, sticky="ew", padx=14, pady=(10, 4))
        tk.Label(trend_hdr, text="UPLOAD ACTIVITY TREND", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent"]).pack(side="left")

        days_count = self._stats_days if getattr(self, "_stats_days", 7) in (7, 14) else 7
        series = self.stats.daily_series(days_count)
        trend_state = {"days": days_count, "default": f"{sum(d['uploaded'] for d in series):,} files ({days_count}d)"}
        trend_info_var = tk.StringVar(value=trend_state["default"])

        days_seg = tk.Frame(trend_hdr, bg=C["card"])
        days_seg.pack(side="right", padx=(8, 0))
        self._stats_day_btns = {}
        tk.Label(trend_hdr, textvariable=trend_info_var, font=("Consolas", 8, "bold"), bg=C["card"], fg=C["sub"]).pack(side="right")

        def _on_trend_hover(entry):
            if entry is None:
                trend_info_var.set(trend_state["default"])
            else:
                trend_info_var.set(
                    f"{entry.get('date', '')}: {entry.get('uploaded', 0):,} files • "
                    f"{format_bytes(entry.get('bytes', 0))} • {entry.get('errors', 0)} err"
                )

        self.daily_chart = DailyTrendChart(trend_card, C, series, on_hover=_on_trend_hover, height=150)
        self.daily_chart.grid(row=2, column=0, sticky="ew", padx=10, pady=(2, 12))

        def _set_trend_days(n_days: int):
            self._stats_days = n_days
            new_series = self.stats.daily_series(n_days)
            trend_state["days"] = n_days
            trend_state["default"] = f"{sum(d['uploaded'] for d in new_series):,} files ({n_days}d)"
            trend_info_var.set(trend_state["default"])
            self.daily_chart.set_series(new_series)
            for d_opt, btn in self._stats_day_btns.items():
                try:
                    if not btn.winfo_exists():
                        continue
                    act = d_opt == n_days
                    bg = C["accent"] if act else C["tag"]
                    fg = C["btn_fg_dark"] if act else C["sub"]
                    btn.configure(bg=bg, fg=fg, font=("Segoe UI", 7, "bold" if act else "normal"))
                    btn._base_bg = bg
                    btn._hover_bg = C["accent_hover"] if act else C["hover"]
                except tk.TclError:
                    pass

        self._set_stats_trend_days = _set_trend_days
        for d_opt in (7, 14):
            act = d_opt == days_count
            dbtn = self._big_btn(
                days_seg,
                f"{d_opt}D",
                lambda n=d_opt: _set_trend_days(n),
                bg=C["accent"] if act else C["tag"],
                fg=C["btn_fg_dark"] if act else C["sub"],
                hover=C["accent_hover"] if act else C["hover"],
                padx=7,
                pady=2,
                font=("Segoe UI", 7, "bold" if act else "normal"),
            )
            dbtn.pack(side="left", padx=(2, 0))
            self._stats_day_btns[d_opt] = dbtn

        cat_card = tk.Frame(analytics, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        cat_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        cat_card.grid_columnconfigure(0, weight=1)
        tk.Frame(cat_card, bg=C["accent2"], height=3).grid(row=0, column=0, sticky="ew")
        tk.Label(cat_card, text="STORAGE BY FILE CATEGORY", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent2"]).grid(row=1, column=0, sticky="w", padx=14, pady=(10, 8))
        cats = self.stats.category_breakdown()
        if not cats:
            tk.Label(
                cat_card,
                text="Category breakdown will appear here as new files finish uploading.",
                font=("Segoe UI", 9),
                bg=C["card"],
                fg=C["sub"],
                wraplength=300,
                justify="left",
            ).grid(row=2, column=0, sticky="w", padx=14, pady=(12, 24))
        else:
            palette = [C["accent"], C["accent2"], C["purple"], C["done"], C["warn"]]
            for c_idx, cat_row in enumerate(cats[:6], start=2):
                bar_color = palette[(c_idx - 1) % len(palette)]
                row_f = tk.Frame(cat_card, bg=C["card"])
                row_f.grid(row=c_idx, column=0, sticky="ew", padx=14, pady=3)
                row_f.grid_columnconfigure(0, weight=1)
                lbl_row = tk.Frame(row_f, bg=C["card"])
                lbl_row.grid(row=0, column=0, sticky="ew")
                tk.Label(lbl_row, text=cat_row["category"], font=("Segoe UI", 9, "bold"), bg=C["card"], fg=C["text"]).pack(side="left")
                tk.Label(
                    lbl_row,
                    text=f"{cat_row['uploaded']:,}  •  {format_bytes(cat_row['bytes'])} ({cat_row['share'] * 100:.0f}%)",
                    font=("Consolas", 8),
                    bg=C["card"],
                    fg=C["sub"],
                ).pack(side="right")
                meter = tk.Canvas(row_f, bg=C["prog_bg"], height=6, bd=0, highlightthickness=0)
                meter.grid(row=1, column=0, sticky="ew", pady=(2, 2))
                meter.bind(
                    "<Configure>",
                    lambda e, m=meter, sh=cat_row["share"], clr=bar_color, tc=C["prog_bg"]: draw_capsule_bar(
                        m, sh, tc, clr, width=e.width, height=e.height
                    ),
                )
            tk.Frame(cat_card, bg=C["card"], height=8).grid(row=len(cats[:6]) + 2, column=0)

        # 2-column Destination Split & Backup Health row
        dest_health = tk.Frame(b, bg=C["bg"])
        dest_health.grid(row=4, column=0, sticky="ew", pady=(0, 8))
        dest_health.grid_columnconfigure(0, weight=1)
        dest_health.grid_columnconfigure(1, weight=1)

        dest_card = tk.Frame(dest_health, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        dest_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        dest_card.grid_columnconfigure(0, weight=1)
        tk.Frame(dest_card, bg=C["accent"], height=3).grid(row=0, column=0, sticky="ew")
        tk.Label(dest_card, text="UPLOADS BY DESTINATION", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent"]).grid(row=1, column=0, sticky="w", padx=14, pady=(10, 8))
        dest_rows = self.stats.destination_breakdown()
        if not dest_rows:
            tk.Label(
                dest_card,
                text="Per-destination breakdown will populate as Telegram or Google Drive uploads complete.",
                font=("Segoe UI", 9),
                bg=C["card"],
                fg=C["sub"],
                wraplength=300,
                justify="left",
            ).grid(row=2, column=0, sticky="w", padx=14, pady=(8, 16))
        else:
            # Stacked multi-destination proportion bar
            stack_bar = tk.Canvas(dest_card, bg=C["prog_bg"], height=10, bd=0, highlightthickness=0)
            stack_bar.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 8))

            def _draw_dest_stack(event, sb=stack_bar, rows=dest_rows):
                try:
                    w, h = event.width, event.height
                    if w < 8 or h < 2:
                        return
                    sb.delete("all")
                    sb.create_rectangle(0, 0, w, h, fill=C["prog_bg"], outline="")
                    x_cur = 0
                    for idx_r, dr in enumerate(rows):
                        seg_clr = C["accent"] if dr["destination"] == "Telegram" else C["accent2"]
                        seg_w = (w - x_cur) if idx_r == len(rows) - 1 else max(4, int(round(w * float(dr.get("share", 0.0)))))
                        if seg_w > 0:
                            sb.create_rectangle(x_cur, 0, min(w, x_cur + seg_w), h, fill=seg_clr, outline="")
                            x_cur += seg_w
                except tk.TclError:
                    pass

            stack_bar.bind("<Configure>", _draw_dest_stack)
            for d_idx, d_row in enumerate(dest_rows, start=3):
                d_clr = C["accent"] if d_row["destination"] == "Telegram" else C["accent2"]
                row_f = tk.Frame(dest_card, bg=C["card"])
                row_f.grid(row=d_idx, column=0, sticky="ew", padx=14, pady=4)
                row_f.grid_columnconfigure(0, weight=1)
                lbl_row = tk.Frame(row_f, bg=C["card"])
                lbl_row.grid(row=0, column=0, sticky="ew")
                icon = "📡" if d_row["destination"] == "Telegram" else "☁️"
                tk.Label(lbl_row, text=f"{icon}  {d_row['destination']}", font=("Segoe UI", 9, "bold"), bg=C["card"], fg=C["text"]).pack(side="left")
                err_note = f" • {d_row['errors']} err" if d_row.get("errors") else ""
                tk.Label(
                    lbl_row,
                    text=f"{d_row['uploaded']:,}  •  {format_bytes(d_row['bytes'])} ({d_row['share'] * 100:.0f}%){err_note}",
                    font=("Consolas", 8),
                    bg=C["card"],
                    fg=C["sub"],
                ).pack(side="right")
                meter = tk.Canvas(row_f, bg=C["prog_bg"], height=6, bd=0, highlightthickness=0)
                meter.grid(row=1, column=0, sticky="ew", pady=(3, 2))
                meter.bind(
                    "<Configure>",
                    lambda e, m=meter, sh=d_row["share"], clr=d_clr, tc=C["prog_bg"]: draw_capsule_bar(
                        m, sh, tc, clr, width=e.width, height=e.height
                    ),
                )
            tk.Frame(dest_card, bg=C["card"], height=8).grid(row=len(dest_rows) + 3, column=0)

        health_card = tk.Frame(dest_health, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        health_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        health_card.grid_columnconfigure((0, 1), weight=1)
        tk.Frame(health_card, bg=C["purple"], height=3).grid(row=0, column=0, columnspan=2, sticky="ew")
        tk.Label(health_card, text="TRANSFER RELIABILITY & HISTORY", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["purple"]).grid(row=1, column=0, columnspan=2, sticky="w", padx=14, pady=(10, 8))
        all_up = int(all_time.get("uploaded", 0) or 0)
        all_err = int(all_time.get("errors", 0) or 0)
        all_bytes = int(all_time.get("bytes", 0) or 0)
        rate = (all_up / max(1, all_up + all_err)) * 100.0 if (all_up + all_err) > 0 else 100.0
        avg_sz = (all_bytes / all_up) if all_up > 0 else 0
        for h_col, (h_lbl, h_val, h_clr) in enumerate([
            ("SUCCESS RATE", f"{rate:.1f}%", C["done"] if rate >= 95 else C["warn"]),
            ("AVG FILE SIZE", format_bytes(avg_sz) if avg_sz else "—", C["accent2"]),
        ]):
            hbox = tk.Frame(health_card, bg=C["card2"])
            hbox.grid(row=2, column=h_col, sticky="ew", padx=(14 if h_col == 0 else 6, 14 if h_col == 1 else 6), pady=(0, 10))
            tk.Label(hbox, text=h_val, font=("Consolas", 13, "bold"), bg=C["card2"], fg=h_clr).pack(pady=(8, 2))
            tk.Label(hbox, text=h_lbl, font=("Segoe UI", 7, "bold"), bg=C["card2"], fg=C["sub"]).pack(pady=(0, 8))
        h_actions = tk.Frame(health_card, bg=C["card"])
        h_actions.grid(row=3, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 12))
        self._big_btn(
            h_actions,
            "🔍  Inspect & Prune History…",
            self._open_history_inspector,
            bg=C["tag"],
            fg=C["accent"],
            padx=12,
            pady=6,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left", padx=(0, 8))
        self._big_btn(
            h_actions,
            "🩺  Run Diagnostics",
            self._open_health_diagnostics,
            bg=C["tag"],
            fg=C["purple"],
            padx=12,
            pady=6,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left")

        # Recent Backed-Up Files (persisted across restarts)
        recent_card = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        recent_card.grid(row=5, column=0, sticky="ew", pady=(0, 8))
        recent_card.grid_columnconfigure(0, weight=1)
        tk.Frame(recent_card, bg=C["done"], height=3).grid(row=0, column=0, sticky="ew")
        rc_hdr = tk.Frame(recent_card, bg=C["card"])
        rc_hdr.grid(row=1, column=0, sticky="ew", padx=14, pady=(10, 6))
        tk.Label(rc_hdr, text="RECENT BACKED-UP FILES (PERSISTENT)", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["done"]).pack(side="left")
        self._big_btn(
            rc_hdr,
            "📄  Full Timeline & Report →",
            self._open_backup_report,
            bg=C["tag"],
            fg=C["accent2"],
            padx=10,
            pady=3,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="right")
        recent_rows = self.stats.recent_transfers_list(8)
        if not recent_rows:
            tk.Label(
                recent_card,
                text="Completed Telegram and Google Drive uploads are remembered here across restarts.",
                font=("Segoe UI", 9),
                bg=C["card"],
                fg=C["sub"],
                anchor="w",
            ).grid(row=2, column=0, sticky="w", padx=14, pady=(4, 14))
        else:
            for r_idx, rec in enumerate(recent_rows, start=2):
                r_bg = C["card2"] if (r_idx % 2) else C["card"]
                rf = tk.Frame(recent_card, bg=r_bg)
                rf.grid(row=r_idx, column=0, sticky="ew", padx=14, pady=1)
                dest = str(rec.get("destination", "Telegram"))
                d_icon = "📡" if dest == "Telegram" else "☁️"
                d_clr = C["accent"] if dest == "Telegram" else C["accent2"]
                tk.Label(rf, text=f"{d_icon} {dest}", font=("Segoe UI", 8, "bold"), bg=r_bg, fg=d_clr, width=14, anchor="w", padx=6, pady=4).pack(side="left")
                tk.Label(rf, text=str(rec.get("name", "")), font=("Segoe UI", 9, "bold"), bg=r_bg, fg=C["text"], anchor="w").pack(side="left", fill="x", expand=True)
                tk.Label(rf, text=format_bytes(rec.get("size", 0)), font=("Consolas", 8), bg=r_bg, fg=C["sub"], padx=10).pack(side="right")
                tk.Label(rf, text=str(rec.get("timestamp", "")), font=("Consolas", 8), bg=r_bg, fg=C["sub"], padx=6).pack(side="right")
            tk.Frame(recent_card, bg=C["card"], height=8).grid(row=len(recent_rows) + 2, column=0)

        foot = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        foot.grid(row=6, column=0, sticky="ew", pady=(2, 12))
        tk.Label(
            foot,
            text=f"Session started: {session.get('start_time', '—')}    •    Average speed: {self.v_avg_speed.get()}    •    Peak speed: {self.v_peak_speed.get()}",
            font=("Segoe UI", 9),
            bg=C["card"],
            fg=C["sub"],
            pady=12,
        ).pack(anchor="w", padx=16)

    def _export_stats_csv_ui(self):
        path = filedialog.asksaveasfilename(
            title="Export TelegramBackup Statistics CSV",
            defaultextension=".csv",
            initialfile=f"telegrambackup_stats_{date.today().isoformat()}.csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            export_stats_csv(self.stats.snapshot(), path, self.v_avg_speed.get(), self.v_peak_speed.get())
            self._log(f"📊  Exported stats CSV to {os.path.basename(path)}", "done")
            self._show_toast("Statistics CSV exported", "done")
            messagebox.showinfo("Export complete", f"Statistics exported to:\n{path}")
        except OSError as exc:
            self._log(f"❌  CSV export failed: {exc}", "err")
            messagebox.showerror("Export failed", str(exc))

    # ── Tab: Settings (Scrollable + Inline Telegram + Quiet Hours + Config IO) ─

    def _tab_settings(self, outer):
        C = self.C
        outer.grid_rowconfigure(2, weight=1)
        hdr = self._page_header(outer, "Settings", "Configure destinations, credentials, bandwidth, Quiet Hours, and backups", row=0)
        h_btns = tk.Frame(hdr, bg=C["bg"])
        h_btns.grid(row=0, column=1, rowspan=2, sticky="e")
        self._big_btn(h_btns, "🧙 Setup Wizard", self._goto_wizard, bg=C["tag"], fg=C["text"], padx=12, pady=9, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
        self._big_btn(h_btns, "💾  Save Settings", self._apply_s, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=18, pady=9, font=("Segoe UI", 10, "bold")).pack(side="left")

        # Sticky Settings Quick-Section Jump Bar
        jump_bar = tk.Frame(outer, bg=C["card2"], highlightbackground=C["border"], highlightthickness=1)
        jump_bar.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self._settings_jump_bar = jump_bar
        tk.Label(jump_bar, text="JUMP TO:", font=("Segoe UI", 7, "bold"), bg=C["card2"], fg=C["sub"]).pack(side="left", padx=(10, 6), pady=5)
        for sec_key, sec_lbl in [
            ("updates", "Updates"),
            ("telegram", "Telegram"),
            ("drive", "Drive"),
            ("network", "Bandwidth"),
            ("quiet", "Quiet Hours"),
            ("reliability", "Reliability"),
            ("eco", "Eco & Battery"),
            ("system", "System"),
            ("backup", "Backup & Health"),
            ("shortcuts", "Shortcuts"),
        ]:
            jb = self._big_btn(
                jump_bar,
                sec_lbl,
                lambda sk=sec_key: self._scroll_settings_to(sk),
                bg=C["tag"],
                fg=C["text"],
                hover=C["hover"],
                padx=8,
                pady=2,
                font=("Segoe UI", 8, "bold"),
            )
            jb.pack(side="left", padx=(0, 4), pady=4)

        sf = ScrollableFrame(outer, bg=C["bg"])
        sf.grid(row=2, column=0, sticky="nsew")
        self._settings_sf = sf
        self._settings_sections = {}
        b = sf.inner

        # 0. Software Updates (GitHub Auto-Update) Card
        upd_card = tk.Frame(b, bg=C["card"], highlightbackground=C["accent"], highlightthickness=1)
        upd_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        self._settings_sections["updates"] = upd_card
        upd_card.grid_columnconfigure(0, weight=1)
        tk.Frame(upd_card, bg=C["accent"], height=3).grid(row=0, column=0, sticky="ew")
        upd_hdr = tk.Frame(upd_card, bg=C["card"])
        upd_hdr.grid(row=1, column=0, sticky="ew", padx=14, pady=(10, 4))
        tk.Label(upd_hdr, text=f"SOFTWARE UPDATES (GITHUB AUTO-UPDATE  •  {GITHUB_REPO})", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent"]).pack(side="left")
        tk.Label(upd_hdr, textvariable=self.v_update_status, font=("Consolas", 8, "bold"), bg=C["card"], fg=C["sub"]).pack(side="right")
        upd_row = tk.Frame(upd_card, bg=C["card"])
        upd_row.grid(row=2, column=0, sticky="ew", padx=14, pady=(2, 10))
        tk.Checkbutton(
            upd_row,
            text="  Automatically check GitHub for updates on startup (preserves all settings & history)",
            variable=self.v_auto_check_updates,
            command=self._apply_s,
            bg=C["card"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["card"],
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left")
        self._big_btn(
            upd_row,
            "↑  Update Now",
            self._open_update_modal,
            bg=C["accent"],
            fg=C["btn_fg_dark"],
            hover=C["accent_hover"],
            padx=12,
            pady=5,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="right", padx=(6, 0))
        self._big_btn(
            upd_row,
            "Check for Updates",
            lambda: self._check_updates_async(silent=False),
            bg=C["tag"],
            fg=C["text"],
            padx=12,
            pady=5,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="right")

        # 1. Inline Telegram Credentials Card
        tg = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        tg.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        self._settings_sections["telegram"] = tg
        tg.grid_columnconfigure(0, weight=1)
        tk.Frame(tg, bg=C["accent"], height=3).grid(row=0, column=0, sticky="ew")
        tk.Label(tg, text="TELEGRAM CONNECTION", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent"]).grid(row=1, column=0, sticky="w", padx=14, pady=(10, 4))
        tk.Checkbutton(
            tg, text="  Enable Telegram Backup", variable=self.v_telegram_enabled, command=self._apply_s,
            bg=C["card"], fg=C["text"], selectcolor=C["tag"], activebackground=C["card"],
            font=("Segoe UI", 10, "bold"), cursor="hand2",
        ).grid(row=2, column=0, sticky="w", padx=14, pady=(0, 4))

        tk.Label(tg, text="BOT TOKEN", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).grid(row=3, column=0, sticky="w", padx=14, pady=(4, 2))
        tok_row = tk.Frame(tg, bg=C["card"])
        tok_row.grid(row=4, column=0, sticky="ew", padx=14)
        tok_row.grid_columnconfigure(0, weight=1)
        self._settings_tok_entry = self._style_entry(tk.Entry(
            tok_row, textvariable=self.v_token, font=("Consolas", 10), bg=C["inp"], fg=C["text"],
            relief="flat", insertbackground=C["text"], show="" if self.v_show_token.get() else "•",
        ))
        self._settings_tok_entry.grid(row=0, column=0, sticky="ew", ipady=7)
        self._big_btn(tok_row, "👁 Show" if not self.v_show_token.get() else "🙈 Hide", self._toggle_token_visibility, bg=C["tag"], fg=C["text"], padx=10, pady=6, font=("Segoe UI", 8)).grid(row=0, column=1, padx=(6, 0))

        self._wentry(tg, "CHAT / GROUP ID (e.g. -1001234567890 or @channel)", self.v_chat, row=5, pad_x=14)
        self._wentry(tg, "FORUM TOPIC / THREAD ID (optional — e.g. 42 or https://t.me/c/.../42)", self.v_telegram_thread_id, row=7, pad_x=14)
        tg_btns = tk.Frame(tg, bg=C["card"])
        tg_btns.grid(row=9, column=0, sticky="w", padx=14, pady=(10, 4))
        self._big_btn(tg_btns, "🔍  Test Bot Token", lambda: self._test_telegram_token(self.fb_tg_settings), bg=C["accent2"], fg="white", hover=C["accent2_hover"], padx=12, pady=6, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 8))
        self._big_btn(tg_btns, "🔄  Apply & Reconnect", self._apply_and_reconnect, bg=C["tag"], fg=C["text"], padx=12, pady=6, font=("Segoe UI", 9)).pack(side="left")
        self.fb_tg_settings = self._wfb(tg, 10)
        self.fb_tg_settings.grid_configure(padx=14, pady=(0, 6))

        # Telegram Large-File Auto-Split (>50 MB)
        split_box = tk.Frame(tg, bg=C["card2"], highlightbackground=C["border"], highlightthickness=1)
        split_box.grid(row=11, column=0, sticky="ew", padx=14, pady=(2, 8))
        split_box.grid_columnconfigure(0, weight=1)
        tk.Checkbutton(
            split_box,
            text="  🧩  Auto-split files >50 MB into Telegram parts (bypasses 50 MB Bot API limit)",
            variable=self.v_split_large_files,
            command=self._apply_s,
            bg=C["card2"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["card2"],
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).grid(row=0, column=0, sticky="w", padx=10, pady=(8, 4))
        split_opts = tk.Frame(split_box, bg=C["card2"])
        split_opts.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 8))
        tk.Label(split_opts, text="Chunk size:", font=("Segoe UI", 9), bg=C["card2"], fg=C["sub"]).pack(side="left")
        split_menu = tk.OptionMenu(split_opts, self.v_split_chunk_label, *SPLIT_CHUNK_CHOICES, command=self._apply_split_chunk_choice)
        self._style_option_menu(split_menu)
        split_menu.pack(side="left", padx=(8, 12))
        self._big_btn(
            split_opts,
            "🧩  Reassemble Split Parts…",
            self._open_split_reassembler,
            bg=C["tag"],
            fg=C["accent"],
            padx=10,
            pady=4,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="right")

        # Telegram Caption Template & Live Preview
        cap_box = tk.Frame(tg, bg=C["card2"], highlightbackground=C["border"], highlightthickness=1)
        cap_box.grid(row=12, column=0, sticky="ew", padx=14, pady=(2, 12))
        cap_box.grid_columnconfigure(0, weight=1)
        cap_hdr = tk.Frame(cap_box, bg=C["card2"])
        cap_hdr.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 4))
        tk.Label(cap_hdr, text="CAPTION TEMPLATE (OPTIONAL)", font=("Segoe UI", 8, "bold"), bg=C["card2"], fg=C["accent"]).pack(side="left")
        cap_presets = tk.Frame(cap_hdr, bg=C["card2"])
        cap_presets.pack(side="right")
        for p_name in CAPTION_PRESETS:
            self._big_btn(
                cap_presets,
                p_name,
                lambda n=p_name: self._apply_caption_preset(n),
                bg=C["tag"],
                fg=C["text"],
                padx=8,
                pady=2,
                font=("Segoe UI", 8, "bold"),
            ).pack(side="left", padx=(4, 0))
        self._caption_template_entry = self._style_entry(tk.Entry(
            cap_box, textvariable=self.v_caption_template, font=("Consolas", 9), bg=C["inp"], fg=C["text"], relief="flat",
        ))
        self._caption_template_entry.grid(row=1, column=0, sticky="ew", padx=10, ipady=5)
        tk.Label(
            cap_box,
            text="Placeholders: " + "  ".join(CAPTION_PLACEHOLDERS) + "  (empty = Standard)",
            font=("Consolas", 7),
            bg=C["card2"],
            fg=C["sub"],
            anchor="w",
            wraplength=680,
            justify="left",
        ).grid(row=2, column=0, sticky="w", padx=10, pady=(4, 2))
        self._caption_preview_var = tk.StringVar(value="")
        self._caption_preview_lbl = tk.Label(
            cap_box,
            textvariable=self._caption_preview_var,
            font=("Consolas", 8),
            bg=C["inp"],
            fg=C["text"],
            justify="left",
            anchor="w",
            padx=8,
            pady=6,
        )
        self._caption_preview_lbl.grid(row=3, column=0, sticky="ew", padx=10, pady=(2, 10))
        if self._caption_template_trace_id:
            try:
                self.v_caption_template.trace_remove("write", self._caption_template_trace_id)
            except tk.TclError:
                pass
        self._caption_template_trace_id = self.v_caption_template.trace_add("write", lambda *_: self._update_caption_preview())
        self._update_caption_preview()

        # Scheduled Daily Telegram Backup Digest
        dig_box = tk.Frame(tg, bg=C["card2"], highlightbackground=C["border"], highlightthickness=1)
        dig_box.grid(row=13, column=0, sticky="ew", padx=14, pady=(0, 12))
        dig_box.grid_columnconfigure(0, weight=1)
        dig_top = tk.Frame(dig_box, bg=C["card2"])
        dig_top.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 4))
        tk.Checkbutton(
            dig_top,
            text="  📊  Send Daily Telegram Backup Digest at (HH:MM):",
            variable=self.v_daily_digest_enabled,
            command=self._apply_s,
            bg=C["card2"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["card2"],
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(side="left")
        self._style_entry(tk.Entry(
            dig_top, textvariable=self.v_daily_digest_time, font=("Consolas", 9), bg=C["inp"], fg=C["text"], relief="flat", width=7,
        )).pack(side="left", padx=(8, 10), ipady=4)
        tk.Checkbutton(
            dig_top,
            text="  Weekdays only",
            variable=self.v_daily_digest_weekdays,
            command=self._apply_s,
            bg=C["card2"],
            fg=C["sub"],
            selectcolor=C["tag"],
            activebackground=C["card2"],
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left")
        self._big_btn(
            dig_top,
            "📨  Send Digest Now",
            lambda: self._send_telegram_digest_async(manual=True),
            bg=C["tag"],
            fg=C["accent"],
            padx=10,
            pady=4,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="right")
        tk.Label(
            dig_box,
            text="Sends one compact daily status report (uploaded count, data sent, coverage %, and Eco/Battery health) to your Telegram chat.",
            font=("Segoe UI", 8),
            bg=C["card2"],
            fg=C["sub"],
            anchor="w",
        ).grid(row=1, column=0, sticky="w", padx=10, pady=(0, 8))

        # 2. Google Drive Connection Card
        drive = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        drive.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        self._settings_sections["drive"] = drive
        drive.grid_columnconfigure(0, weight=1)
        tk.Frame(drive, bg=C["accent2"], height=3).grid(row=0, column=0, sticky="ew")
        tk.Label(drive, text="GOOGLE DRIVE CONNECTION", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent2"]).grid(row=1, column=0, sticky="w", padx=14, pady=(10, 4))
        tk.Checkbutton(
            drive, text="  Enable Google Drive Backup", variable=self.v_drive_enabled, command=self._toggle_destination_controls,
            bg=C["card"], fg=C["text"], selectcolor=C["tag"], activebackground=C["card"],
            font=("Segoe UI", 10, "bold"), cursor="hand2",
        ).grid(row=2, column=0, sticky="w", padx=14, pady=(0, 4))
        self._wentry(drive, "GOOGLE CREDENTIALS JSON", self.v_drive_credentials, row=3, pad_x=14)
        br = tk.Frame(drive, bg=C["card"])
        br.grid(row=5, column=0, sticky="w", padx=14, pady=(8, 4))
        self._big_btn(br, "📂 Browse", self._browse_drive_credentials, bg=C["tag"], fg=C["text"], padx=12, pady=6, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
        self._big_btn(br, "🔗 Connect & Test", lambda: self._test_drive_connection(self.fb_drive), bg=C["accent2"], fg="white", hover=C["accent2_hover"], padx=12, pady=6, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(br, "➕ Create Drive Folder", self._create_drive_folder, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=12, pady=6, font=("Segoe UI", 9, "bold")).pack(side="left")
        self.fb_drive = self._wfb(drive, 6)
        self.fb_drive.grid_configure(padx=14)
        self._wentry(drive, "DRIVE FOLDER ID (optional; leave empty for My Drive root)", self.v_drive_folder_id, row=7, pad_x=14)
        tk.Checkbutton(
            drive,
            text="  🗂️  Mirror watched folder & subfolder hierarchy inside Google Drive",
            variable=self.v_drive_mirror_folders,
            command=self._apply_s,
            bg=C["card"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["card"],
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).grid(row=9, column=0, sticky="w", padx=14, pady=(8, 4))
        tk.Frame(drive, bg=C["card"], height=10).grid(row=10, column=0)
        self._toggle_destination_controls()

        # 3. Network & Bandwidth Control
        network = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        network.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        self._settings_sections["network"] = network
        network.grid_columnconfigure(1, weight=1)
        tk.Frame(network, bg=C["done"], height=3).grid(row=0, column=0, columnspan=3, sticky="ew")
        tk.Label(network, text="NETWORK & BANDWIDTH", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["done"]).grid(row=1, column=0, columnspan=3, sticky="w", padx=14, pady=(10, 6))
        tk.Label(network, text="Upload speed limit", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).grid(row=2, column=0, sticky="w", padx=14, pady=5)
        choices = ["Unlimited", "128 KB/s", "256 KB/s", "512 KB/s", "1 MB/s", "2 MB/s", "5 MB/s", "10 MB/s"]
        menu = tk.OptionMenu(network, self.v_limit_label, *choices, command=self._apply_limit_choice)
        self._style_option_menu(menu)
        menu.grid(row=2, column=1, sticky="w", padx=6, pady=4)
        self._style_entry(tk.Entry(network, textvariable=self.v_custom_bandwidth, font=("Consolas", 9), bg=C["inp"], fg=C["text"], relief="flat", width=16)).grid(row=2, column=2, sticky="w", padx=10, pady=4, ipady=4)
        tk.Label(network, text="Custom, e.g. 500 KB/s", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).grid(row=3, column=2, sticky="w", padx=10)
        tk.Label(network, text="Daily upload quota", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).grid(row=4, column=0, sticky="w", padx=14, pady=5)
        q_menu = tk.OptionMenu(network, self.v_daily_quota_label, *DAILY_QUOTA_CHOICES, command=self._apply_quota_choice)
        self._style_option_menu(q_menu)
        q_menu.grid(row=4, column=1, sticky="w", padx=6, pady=4)
        self._style_entry(tk.Entry(network, textvariable=self.v_custom_quota, font=("Consolas", 9), bg=C["inp"], fg=C["text"], relief="flat", width=16)).grid(row=4, column=2, sticky="w", padx=10, pady=4, ipady=4)
        tk.Label(network, text="Custom, e.g. 750 MB or 3 GB", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).grid(row=5, column=2, sticky="w", padx=10)
        tk.Checkbutton(network, text="  Pause when offline", variable=self.v_pause_offline, bg=C["card"], fg=C["text"], selectcolor=C["tag"], activebackground=C["card"], font=("Segoe UI", 9), cursor="hand2").grid(row=6, column=0, sticky="w", padx=14, pady=(6, 12))
        tk.Label(network, text="Internet check interval (s)", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).grid(row=6, column=1, sticky="e", padx=6)
        self._style_entry(tk.Entry(network, textvariable=self.v_network_interval, font=("Consolas", 9), bg=C["inp"], fg=C["text"], relief="flat", width=8)).grid(row=6, column=2, sticky="w", padx=10, ipady=4)

        # 4. Quiet Hours Schedule Card
        qh = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        qh.grid(row=4, column=0, sticky="ew", pady=(0, 10))
        self._settings_sections["quiet"] = qh
        qh.grid_columnconfigure(3, weight=1)
        tk.Frame(qh, bg=C["purple"], height=3).grid(row=0, column=0, columnspan=4, sticky="ew")
        tk.Label(qh, text="QUIET HOURS SCHEDULE", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["purple"]).grid(row=1, column=0, columnspan=4, sticky="w", padx=14, pady=(10, 6))
        tk.Checkbutton(
            qh, text="  🌙  Enable Quiet Hours (automatically pause uploads during scheduled window)",
            variable=self.v_quiet_enabled, command=self._apply_s,
            bg=C["card"], fg=C["text"], selectcolor=C["tag"], activebackground=C["card"],
            font=("Segoe UI", 9, "bold"), cursor="hand2",
        ).grid(row=2, column=0, columnspan=4, sticky="w", padx=14, pady=(0, 8))
        qh_row = tk.Frame(qh, bg=C["card"])
        qh_row.grid(row=3, column=0, columnspan=4, sticky="w", padx=14, pady=(0, 12))
        tk.Label(qh_row, text="Start (HH:MM):", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).pack(side="left")
        self._style_entry(tk.Entry(qh_row, textvariable=self.v_quiet_start, font=("Consolas", 10), bg=C["inp"], fg=C["text"], relief="flat", width=8)).pack(side="left", padx=(6, 16), ipady=4)
        tk.Label(qh_row, text="End (HH:MM):", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).pack(side="left")
        self._style_entry(tk.Entry(qh_row, textvariable=self.v_quiet_end, font=("Consolas", 10), bg=C["inp"], fg=C["text"], relief="flat", width=8)).pack(side="left", padx=(6, 12), ipady=4)
        tk.Label(qh_row, text="Supports overnight ranges like 22:00 → 07:00", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).pack(side="left")

        # 5. Reliability Card
        backup = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        backup.grid(row=5, column=0, sticky="ew", pady=(0, 10))
        self._settings_sections["reliability"] = backup
        tk.Frame(backup, bg=C["warn"], height=3).grid(row=0, column=0, columnspan=4, sticky="ew")
        tk.Label(backup, text="RELIABILITY", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["warn"]).grid(row=1, column=0, columnspan=4, sticky="w", padx=14, pady=(10, 6))
        for col, (label, var) in enumerate([
            ("Stability delay (s)", self.v_stability_delay),
            ("Retry count", self.v_retry_count),
            ("Retry delay (s)", self.v_retry_delay),
            ("Queue warning", self.v_queue_warning),
        ]):
            tk.Label(backup, text=label, font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).grid(row=2, column=col, sticky="w", padx=14)
            self._style_entry(tk.Entry(backup, textvariable=var, font=("Consolas", 9), bg=C["inp"], fg=C["text"], relief="flat", width=11)).grid(row=3, column=col, sticky="w", padx=14, pady=(2, 10), ipady=4)
        tk.Checkbutton(backup, text="  Enable file stability check before uploading", variable=self.v_stability_enabled, bg=C["card"], fg=C["text"], selectcolor=C["tag"], activebackground=C["card"], font=("Segoe UI", 9), cursor="hand2").grid(row=4, column=0, columnspan=4, sticky="w", padx=14, pady=(0, 6))
        delay_row = tk.Frame(backup, bg=C["card"])
        delay_row.grid(row=5, column=0, columnspan=4, sticky="w", padx=14, pady=(0, 8))
        tk.Label(delay_row, text="New-file upload grace delay:", font=("Segoe UI", 9, "bold"), bg=C["card"], fg=C["text"]).pack(side="left")
        delay_choices = [lbl for lbl, _ in UPLOAD_DELAY_CHOICES]
        delay_menu = tk.OptionMenu(delay_row, self.v_upload_delay_label, *delay_choices, command=lambda _v: self._apply_s())
        self._style_option_menu(delay_menu)
        delay_menu.pack(side="left", padx=(10, 8))
        tk.Label(delay_row, text="Waits after creation/edits so you can rename or edit files without lock errors", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).pack(side="left")
        rescan_row = tk.Frame(backup, bg=C["card"])
        rescan_row.grid(row=6, column=0, columnspan=4, sticky="w", padx=14, pady=(0, 6))
        tk.Label(rescan_row, text="Periodic auto-rescan (catch missed files):", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).pack(side="left")
        rescan_choices = [lbl for lbl, _ in AUTO_RESCAN_CHOICES]
        rescan_menu = tk.OptionMenu(rescan_row, self.v_auto_rescan_label, *rescan_choices, command=lambda _v: self._apply_s())
        self._style_option_menu(rescan_menu)
        rescan_menu.pack(side="left", padx=(10, 8))
        tk.Label(rescan_row, text="Background os.scandir() check for USB / offline drops", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).pack(side="left")
        tk.Checkbutton(
            backup,
            text="  🔍  Scan watched folders automatically when backup starts (catch missed files)",
            variable=self.v_scan_on_startup,
            command=self._apply_s,
            bg=C["card"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["card"],
            font=("Segoe UI", 9),
            cursor="hand2",
        ).grid(row=7, column=0, columnspan=4, sticky="w", padx=14, pady=(0, 6))
        sched_row = tk.Frame(backup, bg=C["card"])
        sched_row.grid(row=8, column=0, columnspan=4, sticky="w", padx=14, pady=(0, 8))
        tk.Checkbutton(
            sched_row,
            text="  🗓️  Daily scheduled auto-scan at (HH:MM):",
            variable=self.v_sched_scan_enabled,
            command=self._apply_s,
            bg=C["card"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["card"],
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(side="left")
        self._style_entry(tk.Entry(
            sched_row, textvariable=self.v_sched_scan_time, font=("Consolas", 9), bg=C["inp"], fg=C["text"], relief="flat", width=7,
        )).pack(side="left", padx=(8, 12), ipady=4)
        tk.Checkbutton(
            sched_row,
            text="  Weekdays only (Mon–Fri)",
            variable=self.v_sched_scan_weekdays,
            command=self._apply_s,
            bg=C["card"],
            fg=C["sub"],
            selectcolor=C["tag"],
            activebackground=C["card"],
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left")
        prio_row = tk.Frame(backup, bg=C["card"])
        prio_row.grid(row=9, column=0, columnspan=4, sticky="w", padx=14, pady=(0, 8))
        tk.Label(prio_row, text="Upload queue order:", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).pack(side="left")
        prio_choices = [lbl for lbl, _ in QUEUE_PRIORITY_CHOICES]
        prio_menu = tk.OptionMenu(prio_row, self.v_queue_priority_label, *prio_choices, command=lambda _v: self._apply_s())
        self._style_option_menu(prio_menu)
        prio_menu.pack(side="left", padx=(10, 8))
        tk.Label(prio_row, text="Quick Upload & Prioritize Next always jump to the front", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).pack(side="left")

        retry_row = tk.Frame(backup, bg=C["card"])
        retry_row.grid(row=10, column=0, columnspan=4, sticky="w", padx=14, pady=(0, 12))
        tk.Label(retry_row, text="Auto-retry failed uploads:", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).pack(side="left")
        retry_choices = [lbl for lbl, _ in AUTO_RETRY_FAILED_CHOICES]
        retry_menu = tk.OptionMenu(retry_row, self.v_auto_retry_label, *retry_choices, command=lambda _v: self._apply_s())
        self._style_option_menu(retry_menu)
        retry_menu.pack(side="left", padx=(10, 8))
        tk.Label(retry_row, text="Automatically re-queue failed items when online & unpaused", font=("Segoe UI", 8), bg=C["card"], fg=C["sub"]).pack(side="left")

        # 5b. Power & Eco Sleep-Cycle Card (PC-friendly CPU/RAM Saver & Battery Guard)
        eco_card = tk.Frame(b, bg=C["card"], highlightbackground=C["accent"], highlightthickness=1)
        eco_card.grid(row=6, column=0, sticky="ew", pady=(0, 10))
        self._settings_sections["eco"] = eco_card
        eco_card.grid_columnconfigure(0, weight=1)
        tk.Frame(eco_card, bg=C["accent"], height=3).grid(row=0, column=0, sticky="ew")
        eco_hdr = tk.Frame(eco_card, bg=C["card"])
        eco_hdr.grid(row=1, column=0, sticky="ew", padx=14, pady=(10, 4))
        tk.Label(eco_hdr, text="POWER, ECO SLEEP-CYCLE & BATTERY GUARD", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent"]).pack(side="left")
        tk.Label(eco_hdr, textvariable=self.v_free_disk_status, font=("Consolas", 8, "bold"), bg=C["tag"], fg=C["text"], padx=7, pady=1).pack(side="right", padx=(6, 0))
        tk.Label(eco_hdr, text="FREE DISK:", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).pack(side="right", padx=(10, 4))
        tk.Label(eco_hdr, textvariable=self.v_power_pill, font=("Consolas", 8, "bold"), bg=C["tag"], fg=C["accent2"], padx=7, pady=1).pack(side="right", padx=(6, 0))
        tk.Label(eco_hdr, text="POWER:", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).pack(side="right", padx=(10, 4))
        tk.Label(eco_hdr, textvariable=self.v_ram_status, font=("Consolas", 8, "bold"), bg=C["tag"], fg=C["done"], padx=7, pady=1).pack(side="right")
        tk.Label(eco_hdr, text="RAM:", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).pack(side="right", padx=(6, 4))

        tk.Checkbutton(
            eco_card,
            text="  🔋  Enable Eco Sleep-Cycle Mode (sleep at ~0% CPU & sync in short scheduled bursts instead of watching all day)",
            variable=self.v_eco_mode,
            command=self._on_eco_setting_changed,
            bg=C["card"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["card"],
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).grid(row=2, column=0, sticky="w", padx=14, pady=(2, 6))

        eco_r1 = tk.Frame(eco_card, bg=C["card"])
        eco_r1.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 6))
        tk.Label(eco_r1, text="Wake & sync every:", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).pack(side="left")
        eco_wake_menu = tk.OptionMenu(
            eco_r1,
            self.v_eco_wake_label,
            *[lbl for lbl, _ in ECO_WAKE_INTERVAL_CHOICES],
            command=lambda _v: self._apply_s(),
        )
        self._style_option_menu(eco_wake_menu)
        eco_wake_menu.pack(side="left", padx=(8, 18))

        tk.Label(eco_r1, text="Max active duty per cycle:", font=("Segoe UI", 9), bg=C["card"], fg=C["text"]).pack(side="left")
        eco_lim_menu = tk.OptionMenu(
            eco_r1,
            self.v_eco_active_label,
            *[lbl for lbl, _ in ECO_ACTIVE_LIMIT_CHOICES],
            command=lambda _v: self._apply_s(),
        )
        self._style_option_menu(eco_lim_menu)
        eco_lim_menu.pack(side="left", padx=(8, 8))

        eco_r2 = tk.Frame(eco_card, bg=C["card"])
        eco_r2.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 6))
        tk.Label(eco_r2, text="Laptop battery guard:", font=("Segoe UI", 9, "bold"), bg=C["card"], fg=C["text"]).pack(side="left")
        pwr_menu = tk.OptionMenu(
            eco_r2,
            self.v_power_guard_label,
            *[lbl for lbl, _ in POWER_GUARD_CHOICES],
            command=lambda _v: self._apply_s(),
        )
        self._style_option_menu(pwr_menu)
        pwr_menu.pack(side="left", padx=(8, 10))
        tk.Label(eco_r2, text="Min free staging disk:", font=("Segoe UI", 9, "bold"), bg=C["card"], fg=C["text"]).pack(side="left", padx=(14, 0))
        disk_menu = tk.OptionMenu(
            eco_r2,
            self.v_min_free_disk_label,
            *[lbl for lbl, _ in MIN_FREE_DISK_CHOICES],
            command=lambda _v: self._apply_s(),
        )
        self._style_option_menu(disk_menu)
        disk_menu.pack(side="left", padx=(8, 0))

        eco_r3 = tk.Frame(eco_card, bg=C["card"])
        eco_r3.grid(row=5, column=0, sticky="ew", padx=14, pady=(0, 12))
        tk.Checkbutton(
            eco_r3,
            text="  🛡️  Windows Efficiency Mode (EcoQoS + Below-Normal priority + idle RAM trim)",
            variable=self.v_eco_power_throttle,
            command=self._apply_s,
            bg=C["card"],
            fg=C["text"],
            selectcolor=C["tag"],
            activebackground=C["card"],
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left")
        self._big_btn(
            eco_r3,
            "⚡  Sync Now",
            self._trigger_eco_sync_now,
            bg=C["accent"],
            fg=C["btn_fg_dark"],
            hover=C["accent_hover"],
            padx=11,
            pady=4,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="right", padx=(6, 0))
        self._big_btn(
            eco_r3,
            "🧹  Trim RAM",
            self._trim_ram_now,
            bg=C["tag"],
            fg=C["accent2"],
            padx=10,
            pady=4,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="right")

        # 6. System Options (Modern 2-column compact tile grid)
        opts = [
            (self.v_autostart, "🚀  Start with Windows", "Adds TelegramBackup to Windows startup registry."),
            (self.v_start_minimized, "▣  Start minimized", "Launches quietly in the system tray (or taskbar if tray is off)."),
            (self.v_bg_mode, "🔄  Run in background", "Backup continues running when the window is closed."),
            (self.v_min_tray, "🔔  Minimize to tray", "Closing the window hides it to the system tray."),
            (self.v_sub, "📂  Include subfolders", "Recursively watch nested directories inside watched folders."),
            (self.v_notifications, "💬  Windows notifications", "Show tray notifications for lifecycle and network events."),
        ]
        sys_card = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        sys_card.grid(row=7, column=0, sticky="ew", pady=(0, 10))
        self._settings_sections["system"] = sys_card
        sys_card.grid_columnconfigure((0, 1), weight=1, uniform="sys_col")
        tk.Frame(sys_card, bg=C["accent2"], height=3).grid(row=0, column=0, columnspan=2, sticky="ew")
        tk.Label(sys_card, text="SYSTEM & STARTUP", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent2"]).grid(row=1, column=0, columnspan=2, sticky="w", padx=14, pady=(10, 6))
        for idx_o, (var, lbl, desc) in enumerate(opts):
            r_o, c_o = divmod(idx_o, 2)
            tile = tk.Frame(sys_card, bg=C["card2"], highlightbackground=C["border"], highlightthickness=1)
            tile.grid(
                row=r_o + 2,
                column=c_o,
                sticky="nsew",
                padx=(14 if c_o == 0 else 5, 5 if c_o == 0 else 14),
                pady=(0, 8),
            )
            tile.grid_columnconfigure(1, weight=1)
            tk.Checkbutton(
                tile,
                variable=var,
                command=self._apply_s,
                bg=C["card2"],
                selectcolor=C["tag"],
                activebackground=C["card2"],
                cursor="hand2",
            ).grid(row=0, column=0, padx=(8, 4), pady=8, sticky="n")
            inf = tk.Frame(tile, bg=C["card2"])
            inf.grid(row=0, column=1, sticky="ew", pady=7, padx=(0, 8))
            tk.Label(inf, text=lbl, font=("Segoe UI", 9, "bold"), bg=C["card2"], fg=C["text"], anchor="w").pack(anchor="w")
            tk.Label(inf, text=desc, font=("Segoe UI", 8), bg=C["card2"], fg=C["sub"], wraplength=280, justify="left", anchor="w").pack(anchor="w")
        tk.Frame(sys_card, bg=C["card"], height=4).grid(row=(len(opts) + 1) // 2 + 2, column=0)

        # 7. Export / Import Config & History Maintenance Card (clean 4x2 equal-width grid)
        cio = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        cio.grid(row=8, column=0, sticky="ew", pady=(0, 10))
        self._settings_sections["backup"] = cio
        tk.Frame(cio, bg=C["accent"], height=3).pack(fill="x")
        tk.Label(cio, text="BACKUP & RESTORE CONFIGURATION", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent"]).pack(anchor="w", padx=14, pady=(10, 4))
        tk.Label(
            cio,
            text="Export settings to migrate to another PC, import a JSON backup, run diagnostics, or safely manage upload history.",
            font=("Segoe UI", 9),
            bg=C["card"],
            fg=C["sub"],
            wraplength=680,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 10))
        cio_btns = tk.Frame(cio, bg=C["card"])
        cio_btns.pack(fill="x", padx=14, pady=(0, 14))
        cio_btns.grid_columnconfigure((0, 1, 2, 3, 4), weight=1, uniform="cio")
        cio_specs = [
            ("📤  Export Config", self._export_config_ui, C["tag"], C["text"], C["hover"]),
            ("📥  Import Config", self._import_config_ui, C["accent2"], "white", C["accent2_hover"]),
            ("🧳  Vault Bundle", self._export_recovery_bundle_ui, C["tag"], C["done"], C["hover"]),
            ("⏪  Restore Snapshot", self._open_snapshot_restore_modal, C["tag"], C["accent"], C["hover"]),
            ("🔍  History Inspector", self._open_history_inspector, C["tag"], C["accent"], C["hover"]),
            ("🔄  Modified Files", self._open_modified_detector, C["tag"], C["warn"], C["hover"]),
            ("🧬  Find Duplicates", self._open_duplicate_finder, C["tag"], C["accent2"], C["hover"]),
            ("📊  Storage Map", self._open_storage_analyzer, C["tag"], C["accent"], C["hover"]),
            ("🩺  Health Diagnostics", self._open_health_diagnostics, C["tag"], C["purple"], C["hover"]),
            ("🧹  Reset History", self._reset_upload_history_ui, C["tag"], C["warn"], C["hover"]),
        ]
        for b_i, (b_txt, b_cmd, b_bg, b_fg, b_hov) in enumerate(cio_specs):
            br_i, bc_i = divmod(b_i, 5)
            self._big_btn(
                cio_btns, b_txt, b_cmd, bg=b_bg, fg=b_fg, hover=b_hov, padx=6, pady=7, font=("Segoe UI", 8, "bold"),
            ).grid(
                row=br_i,
                column=bc_i,
                sticky="ew",
                padx=(0 if bc_i == 0 else 4, 0 if bc_i == 4 else 4),
                pady=(0 if br_i == 0 else 6, 0),
            )

        # 8. Keyboard Shortcuts Reference Card
        sc_card = tk.Frame(b, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        sc_card.grid(row=9, column=0, sticky="ew", pady=(0, 14))
        self._settings_sections["shortcuts"] = sc_card
        tk.Frame(sc_card, bg=C["purple"], height=3).pack(fill="x")
        sc_hdr = tk.Frame(sc_card, bg=C["card"])
        sc_hdr.pack(fill="x", padx=14, pady=(10, 6))
        tk.Label(sc_hdr, text="KEYBOARD SHORTCUTS", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["purple"]).pack(side="left")
        self._big_btn(
            sc_hdr,
            "⌨️  Open Shortcuts Guide (F1)",
            self._open_shortcuts_modal,
            bg=C["tag"],
            fg=C["accent"],
            padx=10,
            pady=3,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="right")
        tk.Label(
            sc_card,
            text="Ctrl+K  Command Palette    •    Ctrl+M  Modified Files    •    Ctrl+R  Audit Report    •    Ctrl+Shift+Z  Zip & Upload Folder    •    Ctrl+U  Quick Upload    •    Ctrl+P  Pause / Resume    •    Ctrl+F  Search Queue    •    Ctrl+Shift+T  Theme    •    F1  Guide    •    Ctrl+1–7  Pages",
            font=("Consolas", 9),
            bg=C["card"],
            fg=C["text"],
            wraplength=680,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 12))

    def _reset_upload_history_ui(self):
        if not messagebox.askyesno(
            "Reset upload history",
            "Clear duplicate-tracking history for Telegram and Google Drive?\n\n"
            "Your source files are NEVER modified or deleted. Previously uploaded files will be eligible to upload again on the next scan.",
        ):
            return
        cleared = clear_upload_history(HISTORY_FILE)
        if self.uploader and hasattr(self.uploader, "history"):
            with self.uploader.history._lock:
                self.uploader.history._items.clear()
                self.uploader.history._dirty = False
        try:
            from drive_backup import DRIVE_HISTORY_FILE
            cleared += clear_upload_history(DRIVE_HISTORY_FILE)
            if self.drive_uploader:
                with self.drive_uploader._history_lock:
                    self.drive_uploader.uploaded.clear()
                    self.drive_uploader._history_dirty = False
        except Exception:
            pass
        self._log(f"🧹  Cleared {cleared:,} duplicate-history record(s).", "warn")
        self._show_toast(f"Cleared {cleared:,} history record(s)", "warn")

    def _toggle_token_visibility(self):
        self.v_show_token.set(not self.v_show_token.get())
        if hasattr(self, "_settings_tok_entry") and self._settings_tok_entry.winfo_exists():
            self._settings_tok_entry.configure(show="" if self.v_show_token.get() else "•")
        self._render_page()

    def _apply_caption_preset(self, preset_name: str):
        if preset_name not in CAPTION_PRESETS:
            return
        self.v_caption_template.set(CAPTION_PRESETS[preset_name].replace("\n", "\\n"))
        self._update_caption_preview()
        self._show_toast(f"Applied '{preset_name}' caption preset — click Save Settings", "info")

    def _update_caption_preview(self):
        var = getattr(self, "_caption_preview_var", None)
        if var is None:
            return
        raw_tpl = self.v_caption_template.get().replace("\\n", "\n")
        rendered = build_telegram_caption(
            "quarterly_report.pdf",
            2_450_000,
            template=raw_tpl,
            folder="Documents",
        )
        # Strip HTML tags for clean plain-text preview display
        plain = re.sub(r"</?(b|i|code|u|s|pre)>", "", rendered)
        var.set("Preview:\n" + plain)

    def _scroll_settings_to(self, section_key: str):
        sf = getattr(self, "_settings_sf", None)
        target = (getattr(self, "_settings_sections", None) or {}).get(section_key)
        if sf is None or target is None:
            return
        try:
            if not sf.winfo_exists() or not target.winfo_exists():
                return
            sf.update_idletasks()
            total_h = max(1, int(sf.inner.winfo_height()))
            view_h = max(1, int(sf.canvas.winfo_height()))
            if total_h <= view_h:
                sf.canvas.yview_moveto(0.0)
                return
            y_pos = max(0, int(target.winfo_y()) - 4)
            frac = min(1.0, y_pos / max(1, total_h))
            sf.canvas.yview_moveto(frac)
        except tk.TclError:
            pass

    def _cycle_power_guard(self):
        modes = [k for _lbl, k in POWER_GUARD_CHOICES]
        cur = parse_power_guard_mode(self.v_power_guard_label.get())
        nxt = modes[(modes.index(cur) + 1) % len(modes)] if cur in modes else modes[0]
        nxt_lbl = format_power_guard_mode(nxt)
        self.v_power_guard_label.set(nxt_lbl)
        self._last_power_status = get_windows_power_status()
        self.v_power_pill.set(self._format_power_pill_text(self._last_power_status, nxt))
        self._check_power_guard_now()
        self._save()
        btn = getattr(self, "_dash_power_badge", None)
        try:
            if btn and btn.winfo_exists():
                btn.configure(
                    fg=self.C["warn"] if self._power_paused else (self.C["accent2"] if nxt != "off" else self.C["sub"]),
                )
        except tk.TclError:
            pass
        self._log(f"🪫  Laptop battery guard set to: {nxt_lbl}.", "accent2")
        self._show_toast(f"Battery Guard: {nxt_lbl}", "info")

    def _override_power_guard(self):
        if not self.running or not self._power_paused:
            return
        self._power_override_date = date.today().isoformat()
        self._power_paused = False
        self._sync_limiter_pause()
        self.v_status.set("Backup Paused" if self.paused else ("Quiet Hours" if self._quiet_paused else "Watching… (Battery override)"))
        self._refresh_status_colors()
        self._log("🔋  Battery Power Guard overridden for today.", "accent2")
        self._show_toast("Battery Power Guard overridden for today", "info")

    def _check_power_guard_now(self):
        g_mode = parse_power_guard_mode(self.v_power_guard_label.get())
        self._last_power_status = get_windows_power_status()
        self.v_power_pill.set(self._format_power_pill_text(self._last_power_status, g_mode))
        if not self.running:
            self._power_paused = False
            return
        p_info = evaluate_power_guard(g_mode, self._last_power_status, overridden_date=self._power_override_date)
        if not p_info["enabled"]:
            self._power_override_date = None
        elif self._power_override_date and self._power_override_date != date.today().isoformat():
            self._power_override_date = None
        if p_info["paused"] and not self._power_paused:
            self._power_paused = True
            self._sync_limiter_pause()
            self.v_status.set(f"Paused ({p_info['reason'] or 'On Battery'})")
            self._refresh_status_colors()
            self._log(f"🪫  Power Guard active ({p_info['reason']}) — uploads paused until AC returns.", "warn")
        elif not p_info["paused"] and self._power_paused:
            self._power_paused = False
            self._sync_limiter_pause()
            if not self.paused and not self._quiet_paused and not self._quota_paused and not self._snooze_paused:
                self.v_status.set("Watching…")
            self._refresh_status_colors()
            self._log("🔌  AC power restored (or guard cleared) — uploads resumed.", "done")

    def _send_telegram_digest_async(self, manual: bool = False):
        if self._sending_digest:
            if manual:
                self._show_toast("Digest send already in progress…", "info")
            return
        tok = self.v_token.get().strip()
        chat = self.v_chat.get().strip()
        if not tok or not chat:
            if manual:
                messagebox.showwarning("Telegram not configured", "Configure Bot Token and Chat ID first to send a digest.")
            return
        self._sending_digest = True
        snap = self.stats.snapshot()
        q_sum = summarize_queue_items(self.queue_items)
        dest_list = []
        if self.v_telegram_enabled.get():
            dest_list.append("Telegram")
        if self.v_drive_enabled.get():
            dest_list.append("Google Drive")
        active_cnt = sum(1 for f in self.watch_folders if f not in self.paused_folders)
        cov_pct = float(self._overall_coverage_pct) if self._overall_coverage_ready else None
        eco_txt = (
            f"Eco ({parse_eco_wake_minutes(self.v_eco_wake_label.get())}m/{parse_eco_active_minutes(self.v_eco_active_label.get())}m)"
            if self.v_eco_mode.get()
            else "Real-Time"
        )
        pwr_txt = self._format_power_pill_text(self._last_power_status, parse_power_guard_mode(self.v_power_guard_label.get()))
        msg = build_telegram_digest_message(
            snap,
            machine_id=get_machine_id(),
            version=VERSION,
            active_folders=active_cnt,
            total_folders=len(self.watch_folders),
            coverage_pct=cov_pct,
            queue_pending=q_sum["pending"],
            queue_errors=q_sum["errors"],
            destinations=" + ".join(dest_list) or "Telegram",
            health=self.v_health.get(),
            power_note=f"{eco_txt} • {pwr_txt}",
        )
        tid = parse_telegram_thread_id(self.v_telegram_thread_id.get())
        if manual:
            self._log("📨  Sending Daily Telegram Backup Digest…", "accent2")

        def _worker():
            ok = False
            err_msg = ""
            loop = asyncio.new_event_loop()
            try:
                async def _send():
                    async with Bot(token=tok) as bot:
                        kw = {"chat_id": chat, "text": msg, "parse_mode": "HTML"}
                        if tid is not None:
                            kw["message_thread_id"] = tid
                        await bot.send_message(**kw)
                loop.run_until_complete(_send())
                ok = True
            except Exception as exc:
                err_msg = str(exc)
            finally:
                loop.close()

            def _done():
                self._sending_digest = False
                if ok:
                    self._last_digest_date = date.today().isoformat()
                    self._log("✅  Daily Telegram Backup Digest sent.", "done")
                    if manual:
                        self._show_toast("Telegram digest sent!", "done")
                else:
                    self._log(f"⚠️  Failed to send Telegram digest: {err_msg}", "warn")
                    if manual:
                        self._show_toast(f"Digest failed: {err_msg[:50]}", "err")

            self._post_ui(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_and_reconnect(self):
        self._apply_s()
        if self.running:
            self._restart_backup()
        else:
            self._start_backup()

    def _apply_s(self):
        set_autostart(self.v_autostart.get(), minimized=self.v_start_minimized.get())
        lim = self._current_limit()
        self.limiter.set_limit(lim)
        self.v_limit_badge.set(f"Limit: {format_limit(lim)}")
        prio_mode = parse_queue_priority(self.v_queue_priority_label.get())
        if self.uploader is not None:
            if hasattr(self.uploader, "set_priority_mode"):
                self.uploader.set_priority_mode(prio_mode)
            self.uploader.split_large_files = bool(self.v_split_large_files.get())
            self.uploader.split_chunk_mb = clamp_split_chunk_mb(self.v_split_chunk_mb.get())
            self.uploader.thread_id = parse_telegram_thread_id(self.v_telegram_thread_id.get())
            self.uploader.folder_threads = dict(self.folder_threads)
        if self.drive_uploader is not None:
            if hasattr(self.drive_uploader, "set_priority_mode"):
                self.drive_uploader.set_priority_mode(prio_mode)
            self.drive_uploader.mirror_folders = bool(self.v_drive_mirror_folders.get())
            self.drive_uploader.watch_folders = list(self.watch_folders)
        delay_s = parse_upload_delay_seconds(self.v_upload_delay_label.get())
        for w_h in getattr(self, "_watchers", []):
            w_h.upload_delay = float(delay_s)
        apply_windows_eco_mode(bool(self.v_eco_power_throttle.get()))
        min_disk = parse_min_free_disk_mb(self.v_min_free_disk_label.get())
        if self.uploader is not None:
            self.uploader.min_free_disk_mb = min_disk
        self.v_free_disk_status.set(evaluate_disk_space_guard(get_disk_free_mb(self._archive_staging_dir), min_disk)["free_label"])
        self._refresh_ram_status()
        self._save()
        self._check_quiet_hours_now()
        self._check_daily_quota_now()
        self._check_power_guard_now()
        self._refresh_dashboard_quota_meter()
        self._log("⚙️  Settings saved.", "sub")
        self._show_toast("Settings saved", "done")

    def _export_recovery_bundle_ui(self):
        out_path = filedialog.asksaveasfilename(
            title="Export Portable Vault Recovery Bundle (.zip)",
            defaultextension=".zip",
            initialfile=f"telegrambackup_vault_{date.today().isoformat()}.zip",
            filetypes=[("ZIP archives", "*.zip"), ("All files", "*.*")],
        )
        if not out_path:
            return
        ans = messagebox.askyesnocancel(
            "Protect Secrets in Vault Bundle?",
            "Redact sensitive bot token, chat ID, and Google credentials path inside config.json?\n\n"
            "• YES (Recommended): Safe to store in cloud or troubleshoot without leaking secrets.\n"
            "• NO: Include private token & credentials for full self-migration to your own PC.",
        )
        if ans is None:
            return
        include_secrets = not bool(ans)
        cfg_snap = self._collect_config_dict()
        self.stats.flush()
        if self.uploader and hasattr(self.uploader, "history"):
            self.uploader.history.flush(force=True)
        if self.drive_uploader and hasattr(self.drive_uploader, "_flush_history"):
            try:
                self.drive_uploader._flush_history(force=True)
            except Exception:
                pass
        try:
            from drive_backup import DRIVE_HISTORY_FILE
            gd_hist_path = DRIVE_HISTORY_FILE
        except Exception:
            gd_hist_path = None
        self._show_toast("Creating Portable Vault Bundle…", "info")

        def _worker():
            try:
                res = create_recovery_bundle(
                    out_path,
                    config_dict=cfg_snap,
                    history_path=HISTORY_FILE,
                    drive_history_path=gd_hist_path,
                    stats_path=STATS_FILE,
                    include_secrets=include_secrets,
                )
            except Exception as exc:
                self._post_ui(lambda e=str(exc): (self._log(f"❌  Vault bundle export failed: {e}", "err"), messagebox.showerror("Export failed", e)))
                return

            def _done():
                sec_note = "private secrets included" if res["secrets_included"] else "secrets redacted"
                self._log(
                    f"🧳  Exported Portable Vault Bundle: {os.path.basename(res['zip_path'])} "
                    f"({format_bytes(res['zip_bytes'])}, {len(res['files_included'])} files, {sec_note}).",
                    "done",
                )
                self._show_toast(f"Vault bundle exported ({format_bytes(res['zip_bytes'])})", "done")

            self._post_ui(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _open_snapshot_restore_modal(self):
        """Open a modal listing rolling .bak1-.bak5 config snapshots for safe 1-click rollback."""
        prev = getattr(self, "_last_snapshot_dlg", None)
        if prev is not None:
            try:
                if prev.winfo_exists():
                    prev.destroy()
            except tk.TclError:
                pass
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("Restore Rolling Configuration Snapshot")
        dlg.geometry("680x440")
        dlg.minsize(540, 340)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)

        tk.Frame(dlg, bg=C["accent"], height=3).pack(fill="x")
        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(14, 8))
        tk.Label(hdr, text="⏪  Rolling Configuration Snapshots", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).pack(anchor="w")
        tk.Label(
            hdr,
            text="Automatic snapshots saved prior to settings changes (.bak1 newest → .bak5 oldest). Upload history is never touched.",
            font=("Segoe UI", 9),
            bg=C["bg"],
            fg=C["sub"],
        ).pack(anchor="w", pady=(2, 0))

        tf = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        tf.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        tf.grid_rowconfigure(0, weight=1)
        tf.grid_columnconfigure(0, weight=1)
        cols = ("slot", "saved", "folders", "theme", "size")
        tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="browse")
        for col, title, w in [
            ("slot", "Slot", 72),
            ("saved", "Saved Timestamp", 175),
            ("folders", "Folders", 88),
            ("theme", "Theme", 86),
            ("size", "Size", 90),
        ]:
            tree.heading(col, text=title)
            tree.column(col, width=w, anchor="w" if col == "saved" else "center")
        tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tf, orient="vertical", command=tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=sb.set)
        tree.tag_configure("odd", background=C["odd_row"])
        tree.tag_configure("even", background=C["bg"])

        snap_state = {"rows": [], "by_iid": {}}

        def _populate():
            tree.delete(*tree.get_children())
            snaps = list_config_snapshots(CONFIG_FILE)
            snap_state["rows"] = snaps
            snap_state["by_iid"] = {}
            if not snaps:
                status_lbl.configure(text="No rolling snapshots yet — snapshots are created automatically whenever you save settings.", fg=C["sub"])
                restore_btn.configure(state="disabled")
                return
            for idx, item in enumerate(snaps):
                iid = str(item["slot"])
                snap_state["by_iid"][iid] = item
                tree.insert(
                    "",
                    "end",
                    iid=iid,
                    values=(f".bak{item['slot']}", item["modified_at"], item["folders_count"], item["theme"], format_bytes(item["size"])),
                    tags=("odd" if idx % 2 else "even",),
                )
            first_iid = str(snaps[0]["slot"])
            tree.selection_set(first_iid)
            restore_btn.configure(state="normal")
            status_lbl.configure(text=f"Found {len(snaps)} rolling snapshot(s). Select one to restore.", fg=C["done"])

        def _restore_sel():
            sel = tree.selection()
            if not sel or sel[0] not in snap_state["by_iid"]:
                return
            rec = snap_state["by_iid"][sel[0]]
            if not messagebox.askyesno(
                "Restore Configuration Snapshot",
                f"Restore settings from .bak{rec['slot']} ({rec['modified_at']}, {rec['folders_count']} folders)?\n\n"
                "Your current settings will be rotated into .bak1 first before restoring.",
                parent=dlg,
            ):
                return
            try:
                data = import_config_file(rec["path"])
                self._apply_config_dict(data)
                self._save()
                self._apply_theme()
                self._rebuild()
                self._update_fc_async()
                if self.running:
                    self._restart_backup()
                dlg.destroy()
                self._log(f"⏪  Restored configuration snapshot .bak{rec['slot']} ({rec['modified_at']}).", "done")
                self._show_toast(f"Restored config snapshot .bak{rec['slot']}", "done")
            except Exception as exc:
                messagebox.showerror("Restore failed", str(exc), parent=dlg)

        status_lbl = tk.Label(dlg, text="", font=("Segoe UI", 9), bg=C["bg"], fg=C["sub"], anchor="w")
        status_lbl.pack(fill="x", padx=20, pady=(0, 8))

        foot = tk.Frame(dlg, bg=C["bg"])
        foot.pack(fill="x", padx=20, pady=(0, 16))
        restore_btn = self._big_btn(
            foot, "⏪  Restore Selected", _restore_sel,
            bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=16, pady=8, font=("Segoe UI", 9, "bold"),
        )
        restore_btn.pack(side="left")
        self._big_btn(foot, "🔄  Refresh", _populate, bg=C["tag"], fg=C["text"], padx=12, pady=8, font=("Segoe UI", 9)).pack(side="left", padx=(8, 0))
        self._big_btn(foot, "Close", dlg.destroy, bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9)).pack(side="right")

        dlg._snap_tree = tree
        dlg._snap_state = snap_state
        dlg._snap_populate = _populate
        dlg._snap_restore = _restore_sel
        self._last_snapshot_dlg = dlg
        tree.bind("<Double-1>", lambda _e: _restore_sel())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        _populate()

    def _export_config_ui(self):
        path = filedialog.asksaveasfilename(
            title="Export TelegramBackup Configuration",
            defaultextension=".json",
            initialfile="telegrambackup_config.json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            export_config_file(self._collect_config_dict(), path)
            self._log(f"📤  Exported config to {os.path.basename(path)}", "done")
            messagebox.showinfo("Export complete", f"Configuration exported to:\n{path}")
        except OSError as exc:
            self._log(f"❌  Config export failed: {exc}", "err")
            messagebox.showerror("Export failed", str(exc))

    def _import_config_ui(self):
        path = filedialog.askopenfilename(
            title="Import TelegramBackup Configuration",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            data = import_config_file(path)
            self._apply_config_dict(data)
            self._save()
            self._apply_theme()
            self._rebuild()
            self._update_fc_async()
            if self.running:
                self._restart_backup()
            self._log(f"📥  Imported config from {os.path.basename(path)}", "done")
            messagebox.showinfo("Import complete", "Configuration imported and applied.")
        except Exception as exc:
            self._log(f"❌  Config import failed: {exc}", "err")
            messagebox.showerror("Import failed", str(exc))

    def _apply_config_dict(self, cfg: dict):
        if "token" in cfg: self.v_token.set(str(cfg["token"]))
        if "chat_id" in cfg: self.v_chat.set(str(cfg["chat_id"]))
        if "telegram_thread_id" in cfg: self.v_telegram_thread_id.set(format_telegram_thread_id(cfg["telegram_thread_id"]))
        if "caption_template" in cfg: self.v_caption_template.set(str(cfg["caption_template"]))
        if "split_large_files" in cfg: self.v_split_large_files.set(bool(cfg["split_large_files"]))
        if "split_chunk_mb" in cfg:
            cmb = clamp_split_chunk_mb(cfg["split_chunk_mb"])
            self.v_split_chunk_mb.set(str(cmb))
            self.v_split_chunk_label.set(f"{cmb} MB")
        if "telegram_enabled" in cfg: self.v_telegram_enabled.set(bool(cfg["telegram_enabled"]))
        if "drive_enabled" in cfg: self.v_drive_enabled.set(bool(cfg["drive_enabled"]))
        if "drive_credentials" in cfg: self.v_drive_credentials.set(str(cfg["drive_credentials"]))
        if "drive_folder_id" in cfg: self.v_drive_folder_id.set(str(cfg["drive_folder_id"]))
        if "drive_folder_name" in cfg: self.v_drive_folder_name.set(str(cfg["drive_folder_name"]))
        if "drive_mirror_folders" in cfg: self.v_drive_mirror_folders.set(bool(cfg["drive_mirror_folders"]))
        if "watch_folders" in cfg and isinstance(cfg["watch_folders"], list):
            self.watch_folders = list(cfg["watch_folders"])
        if "paused_folders" in cfg and isinstance(cfg["paused_folders"], list):
            self.paused_folders = set(cfg["paused_folders"])
        if "folder_destinations" in cfg and isinstance(cfg["folder_destinations"], dict):
            self.folder_destinations = {
                str(k): normalize_folder_dest_mode(v)
                for k, v in cfg["folder_destinations"].items()
                if k
            }
        if "folder_ignore_patterns" in cfg and isinstance(cfg["folder_ignore_patterns"], dict):
            self.folder_ignore_patterns = {
                str(k): parse_ignore_patterns(v)
                for k, v in cfg["folder_ignore_patterns"].items()
                if k and parse_ignore_patterns(v)
            }
        if "folder_threads" in cfg and isinstance(cfg["folder_threads"], dict):
            self.folder_threads = {
                str(k): format_telegram_thread_id(v)
                for k, v in cfg["folder_threads"].items()
                if k and format_telegram_thread_id(v)
            }
        if "subfolders" in cfg: self.v_sub.set(bool(cfg["subfolders"]))
        if "all_files" in cfg: self.v_all_files.set(bool(cfg["all_files"]))
        if "categories" in cfg and isinstance(cfg["categories"], list):
            cats = set(cfg["categories"])
            for c, v in self.v_cats.items():
                v.set(c in cats)
        if "autostart" in cfg: self.v_autostart.set(bool(cfg["autostart"]))
        if "bg_mode" in cfg: self.v_bg_mode.set(bool(cfg["bg_mode"]))
        if "min_tray" in cfg: self.v_min_tray.set(bool(cfg["min_tray"]))
        if "start_minimized" in cfg: self.v_start_minimized.set(bool(cfg["start_minimized"]))
        if "notifications" in cfg: self.v_notifications.set(bool(cfg["notifications"]))
        if "theme" in cfg and cfg["theme"] in THEMES: self.theme_name.set(cfg["theme"])
        if "stability_enabled" in cfg: self.v_stability_enabled.set(bool(cfg["stability_enabled"]))
        if "stability_delay" in cfg: self.v_stability_delay.set(str(cfg["stability_delay"]))
        if "retry_count" in cfg: self.v_retry_count.set(str(cfg["retry_count"]))
        if "retry_delay" in cfg: self.v_retry_delay.set(str(cfg["retry_delay"]))
        if "bandwidth_limit" in cfg:
            lim = parse_limit(cfg["bandwidth_limit"])
            self.v_bandwidth.set(str(lim))
            self.v_limit_label.set(format_limit(lim))
            self.v_limit_badge.set(f"Limit: {format_limit(lim)}")
        if "custom_bandwidth" in cfg:
            self.v_custom_bandwidth.set(str(cfg["custom_bandwidth"]))
            self.v_limit_badge.set(f"Limit: {format_limit(self._current_limit())}")
        if "daily_quota_mb" in cfg:
            q_mb = parse_data_quota(cfg["daily_quota_mb"])
            self.v_daily_quota_mb.set(str(q_mb))
            self.v_daily_quota_label.set(format_data_quota(q_mb))
            self.v_custom_quota.set(
                format_data_quota(q_mb) if q_mb and q_mb not in DAILY_QUOTA_PRESETS else ""
            )
        if "pause_when_offline" in cfg: self.v_pause_offline.set(bool(cfg["pause_when_offline"]))
        if "network_check_interval" in cfg: self.v_network_interval.set(str(cfg["network_check_interval"]))
        if "queue_warning" in cfg: self.v_queue_warning.set(str(cfg["queue_warning"]))
        if "smart_ignore" in cfg: self.v_smart_ignore.set(bool(cfg["smart_ignore"]))
        if "ignore_patterns" in cfg:
            self.v_ignore_patterns.set(", ".join(parse_ignore_patterns(cfg["ignore_patterns"])))
        if "custom_extensions" in cfg:
            self.v_custom_exts.set(", ".join(parse_extensions(cfg["custom_extensions"])))
        if "min_file_size_kb" in cfg: self.v_min_size_kb.set(str(cfg["min_file_size_kb"]))
        if "max_file_size_mb" in cfg: self.v_max_size_mb.set(str(cfg["max_file_size_mb"]))
        if "max_file_age_days" in cfg: self.v_max_age_days.set(str(parse_max_age_days(cfg["max_file_age_days"])))
        if "watch_modified" in cfg: self.v_watch_modified.set(bool(cfg["watch_modified"]))
        if "quiet_hours_enabled" in cfg: self.v_quiet_enabled.set(bool(cfg["quiet_hours_enabled"]))
        if "quiet_hours_start" in cfg: self.v_quiet_start.set(str(cfg["quiet_hours_start"]))
        if "quiet_hours_end" in cfg: self.v_quiet_end.set(str(cfg["quiet_hours_end"]))
        if "auto_rescan_minutes" in cfg:
            self.v_auto_rescan_label.set(format_rescan_interval(parse_rescan_interval(cfg["auto_rescan_minutes"])))
        if "scan_on_startup" in cfg:
            self.v_scan_on_startup.set(bool(cfg["scan_on_startup"]))
        if "scheduled_scan_enabled" in cfg:
            self.v_sched_scan_enabled.set(bool(cfg["scheduled_scan_enabled"]))
        if "scheduled_scan_time" in cfg:
            self.v_sched_scan_time.set(str(cfg["scheduled_scan_time"]))
        if "scheduled_scan_weekdays_only" in cfg:
            self.v_sched_scan_weekdays.set(bool(cfg["scheduled_scan_weekdays_only"]))
        if "queue_priority" in cfg:
            self.v_queue_priority_label.set(format_queue_priority(cfg["queue_priority"]))
        if "auto_retry_failed_minutes" in cfg:
            self.v_auto_retry_label.set(
                format_auto_retry_interval(parse_auto_retry_minutes(cfg["auto_retry_failed_minutes"]))
            )
        if "upload_delay_seconds" in cfg:
            self.v_upload_delay_label.set(
                format_upload_delay(parse_upload_delay_seconds(cfg["upload_delay_seconds"]))
            )
        if "auto_check_updates" in cfg:
            self.v_auto_check_updates.set(bool(cfg["auto_check_updates"]))
        if "skipped_update_version" in cfg:
            self._skipped_update_version = str(cfg["skipped_update_version"] or "")
        if "eco_mode_enabled" in cfg:
            self.v_eco_mode.set(bool(cfg["eco_mode_enabled"]))
        if "eco_wake_interval_minutes" in cfg:
            self.v_eco_wake_label.set(
                format_eco_wake_interval(parse_eco_wake_minutes(cfg["eco_wake_interval_minutes"]))
            )
        if "eco_active_limit_minutes" in cfg:
            self.v_eco_active_label.set(
                format_eco_active_limit(parse_eco_active_minutes(cfg["eco_active_limit_minutes"]))
            )
        if "eco_power_throttle" in cfg:
            self.v_eco_power_throttle.set(bool(cfg["eco_power_throttle"]))
        if "power_guard_mode" in cfg:
            pg = parse_power_guard_mode(cfg["power_guard_mode"])
            self.v_power_guard_label.set(format_power_guard_mode(pg))
            self.v_power_pill.set(self._format_power_pill_text(self._last_power_status, pg))
        if "daily_digest_enabled" in cfg:
            self.v_daily_digest_enabled.set(bool(cfg["daily_digest_enabled"]))
        if "daily_digest_time" in cfg:
            self.v_daily_digest_time.set(str(cfg["daily_digest_time"] or DAILY_DIGEST_DEFAULT_TIME))
        if "daily_digest_weekdays_only" in cfg:
            self.v_daily_digest_weekdays.set(bool(cfg["daily_digest_weekdays_only"]))
        if "min_free_disk_mb" in cfg:
            md_mb = parse_min_free_disk_mb(cfg["min_free_disk_mb"])
            self.v_min_free_disk_label.set(format_min_free_disk_mb(md_mb))
            self.v_free_disk_status.set(evaluate_disk_space_guard(get_disk_free_mb(self._archive_staging_dir), md_mb)["free_label"])

    # ── In-App GitHub Auto-Updater ────────────────────────────────────────────

    def _refresh_update_banner(self):
        """Show post-update proof banner or available-update banner on Dashboard row 0."""
        bar = getattr(self, "_dash_update_bar", None)
        if not bar:
            return
        try:
            if not bar.winfo_exists():
                return
        except tk.TclError:
            return
        for w in bar.winfo_children():
            w.destroy()
        C = self.C

        # 1. Post-update proof / failure banner (highest priority immediately after an update)
        receipt = getattr(self, "_update_receipt", None)
        if isinstance(receipt, dict) and receipt.get("to_version"):
            ok = bool(receipt.get("verified"))
            accent_c = C["done"] if ok else C["warn"]
            bar.configure(bg=C["card2"], highlightbackground=accent_c, highlightthickness=1)
            bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
            bar.grid_columnconfigure(0, weight=1)
            tk.Frame(bar, bg=accent_c, height=2).grid(row=0, column=0, sticky="ew")
            row = tk.Frame(bar, bg=C["card2"])
            row.grid(row=1, column=0, sticky="ew", padx=12, pady=7)
            row.grid_columnconfigure(0, weight=1)
            left = tk.Frame(row, bg=C["card2"])
            left.grid(row=0, column=0, sticky="ew")
            if ok:
                fr = receipt.get("from_version") or "previous"
                sha = receipt.get("sha256") or ""
                sha_note = f" • SHA-256 {sha[:8]}" if sha else ""
                tk.Label(
                    left,
                    text=f"✓  Successfully updated to TelegramBackup {VERSION}",
                    font=("Segoe UI", 9, "bold"),
                    bg=C["card2"],
                    fg=C["done"],
                    anchor="w",
                ).pack(side="left")
                tk.Label(
                    left,
                    text=f"   (upgraded from {fr}{sha_note} • all settings preserved)",
                    font=("Segoe UI", 8),
                    bg=C["card2"],
                    fg=C["sub"],
                    anchor="w",
                ).pack(side="left")
            else:
                tgt = receipt.get("to_version", "")
                tk.Label(
                    left,
                    text=f"⚠  Update to {tgt} did not replace the executable (still {VERSION})",
                    font=("Segoe UI", 9, "bold"),
                    bg=C["card2"],
                    fg=C["warn"],
                    anchor="w",
                ).pack(side="left")
            right = tk.Frame(row, bg=C["card2"])
            right.grid(row=0, column=1, sticky="e")
            if not ok:
                log_dir = os.path.join(tempfile.gettempdir(), "TelegramBackup_Update")
                self._big_btn(
                    right,
                    "Open Update Log",
                    lambda d=log_dir: open_in_explorer(d),
                    bg=C["tag"],
                    fg=C["text"],
                    padx=9,
                    pady=4,
                    font=("Segoe UI", 8),
                ).pack(side="left", padx=(0, 5))
                self._big_btn(
                    right,
                    "GitHub Releases",
                    lambda: webbrowser.open(RELEASES_PAGE_URL),
                    bg=C["accent"],
                    fg=C["btn_fg_dark"],
                    hover=C["accent_hover"],
                    padx=9,
                    pady=4,
                    font=("Segoe UI", 8, "bold"),
                ).pack(side="left", padx=(0, 5))
            self._big_btn(
                right,
                "Dismiss",
                self._dismiss_update_receipt,
                bg=C["tag"],
                fg=C["text"],
                padx=9,
                pady=4,
                font=("Segoe UI", 8, "bold"),
            ).pack(side="left")
            return

        # 2. Available update notification banner
        info = self._update_info
        if (
            not isinstance(info, dict)
            or not info.get("update_available")
            or (info.get("latest_version") and info.get("latest_version") == self._skipped_update_version)
        ):
            bar.grid_remove()
            return
        C = self.C
        latest = str(info.get("latest_version") or "new release")
        bar.configure(bg=C["card2"], highlightbackground=C["accent"], highlightthickness=1)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        bar.grid_columnconfigure(0, weight=1)
        tk.Frame(bar, bg=C["accent"], height=2).grid(row=0, column=0, sticky="ew")
        row = tk.Frame(bar, bg=C["card2"])
        row.grid(row=1, column=0, sticky="ew", padx=12, pady=7)
        row.grid_columnconfigure(0, weight=1)
        left = tk.Frame(row, bg=C["card2"])
        left.grid(row=0, column=0, sticky="ew")
        tk.Label(
            left,
            text=f"↑  TelegramBackup {latest} is available",
            font=("Segoe UI", 9, "bold"),
            bg=C["card2"],
            fg=C["accent"],
            anchor="w",
        ).pack(side="left")
        tk.Label(
            left,
            text=f"   ({VERSION} → {latest} • preserves all settings)",
            font=("Segoe UI", 8),
            bg=C["card2"],
            fg=C["sub"],
            anchor="w",
        ).pack(side="left")
        right = tk.Frame(row, bg=C["card2"])
        right.grid(row=0, column=1, sticky="e")
        self._big_btn(
            right,
            "Update Now",
            self._open_update_modal,
            bg=C["accent"],
            fg=C["btn_fg_dark"],
            hover=C["accent_hover"],
            padx=11,
            pady=4,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left", padx=(0, 5))
        rel_url = str(info.get("release_url") or RELEASES_PAGE_URL)
        self._big_btn(
            right,
            "Release Notes",
            lambda u=rel_url: webbrowser.open(u),
            bg=C["tag"],
            fg=C["text"],
            padx=9,
            pady=4,
            font=("Segoe UI", 8),
        ).pack(side="left", padx=(0, 5))
        self._big_btn(
            right,
            "Skip",
            lambda: self._dismiss_update_banner(skip_version=True),
            bg=C["tag"],
            fg=C["sub"],
            padx=8,
            pady=4,
            font=("Segoe UI", 8),
        ).pack(side="left", padx=(0, 4))
        self._big_btn(
            right,
            "✕",
            lambda: self._dismiss_update_banner(skip_version=False),
            bg=C["card2"],
            fg=C["sub"],
            hover=C["hover"],
            padx=6,
            pady=3,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left")

    def _dismiss_update_receipt(self):
        self._update_receipt = None
        self._refresh_update_banner()

    def _dismiss_update_banner(self, skip_version: bool = False):
        if skip_version and isinstance(self._update_info, dict):
            latest = str(self._update_info.get("latest_version") or "")
            if latest:
                self._skipped_update_version = latest
                self._save()
                self._show_toast(f"Skipped update notification for {latest}", "info")
        bar = getattr(self, "_dash_update_bar", None)
        if bar is not None:
            try:
                if bar.winfo_exists():
                    bar.grid_remove()
            except tk.TclError:
                pass
        if skip_version and self.cur_step == 8:
            self._build_sidebar()

    def _check_updates_async(self, silent: bool = False):
        """Check GitHub Releases off the Tk main thread and notify if a newer release exists."""
        if self._checking_updates:
            return
        self._checking_updates = True
        self.v_update_status.set("Checking GitHub for updates…")

        def _worker():
            res = check_for_updates(VERSION)
            self._post_ui(self._on_update_check_done, res, silent)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_check_done(self, res: dict, silent: bool):
        self._checking_updates = False
        if not isinstance(res, dict) or not res.get("ok"):
            err = (res or {}).get("error", "Unable to reach GitHub")
            self.v_update_status.set(f"Check failed ({truncate_middle(str(err), 38)})")
            if not silent:
                self._log(f"⚠️  Update check failed: {err}", "warn")
                self._show_toast("Could not check GitHub for updates", "warn")
            return
        self._update_info = res
        latest = str(res.get("latest_version") or VERSION)
        if res.get("update_available"):
            self.v_update_status.set(f"Update {latest} available (current: {VERSION})")
            self._refresh_update_banner()
            if self.cur_step == 8:
                self._build_sidebar()
            self._log(f"⬆️  Update available: TelegramBackup {latest} (running {VERSION})", "accent")
            if (not silent) or (latest != self._skipped_update_version):
                self._show_toast(
                    f"TelegramBackup {latest} is available on GitHub",
                    kind="info",
                    duration_ms=5500,
                    action_label="Update Now",
                    action_cmd=self._open_update_modal,
                )
        else:
            self.v_update_status.set(f"Up to date ({VERSION})")
            self._refresh_update_banner()
            if not silent:
                self._show_toast(f"You're already on the latest version ({VERSION})", "done")

    def _open_update_modal(self):
        """Open the themed Software Update modal for safe one-click GitHub auto-updating."""
        prev = getattr(self, "_last_update_dlg", None)
        if prev is not None:
            try:
                if prev.winfo_exists():
                    prev.destroy()
            except tk.TclError:
                pass
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title(f"Software Update — TelegramBackup {VERSION}")
        dlg.geometry("620x480")
        dlg.minsize(520, 400)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)
        apply_windows_titlebar_theme(dlg, self.theme_name.get() == "dark")
        try:
            x = self.winfo_rootx() + max(40, (self.winfo_width() - 620) // 2)
            y = self.winfo_rooty() + max(30, (self.winfo_height() - 480) // 2)
            dlg.geometry(f"620x480+{x}+{y}")
        except tk.TclError:
            pass

        dlg.grid_rowconfigure(2, weight=1)
        dlg.grid_columnconfigure(0, weight=1)

        cancel_ev = threading.Event()
        state = {"updating": False, "info": dict(self._update_info) if isinstance(self._update_info, dict) else None}

        # Top 3px accent stripe
        tk.Frame(dlg, bg=C["accent"], height=3).grid(row=0, column=0, sticky="ew")

        # Header + safety guarantee
        hdr = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        hdr.grid(row=1, column=0, sticky="ew", padx=16, pady=(12, 8))
        hdr.grid_columnconfigure(0, weight=1)
        h_top = tk.Frame(hdr, bg=C["card"])
        h_top.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 4))
        title_var = tk.StringVar(value="Checking GitHub Releases…")
        ver_var = tk.StringVar(value=f"Current: {VERSION}")
        tk.Label(h_top, textvariable=title_var, font=("Segoe UI", 12, "bold"), bg=C["card"], fg=C["text"]).pack(side="left")
        tk.Label(h_top, textvariable=ver_var, font=("Consolas", 9, "bold"), bg=C["tag"], fg=C["accent"], padx=8, pady=2).pack(side="right")
        tk.Label(
            hdr,
            text="All user settings, credentials, watched folders, and backup history (.tgbackup_v3_* & .tgbackup_v4_stats.json) live in your home folder and are automatically snapshotted before applying any update.",
            font=("Segoe UI", 8),
            bg=C["card"],
            fg=C["sub"],
            wraplength=560,
            justify="left",
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))

        # Release notes box
        notes_card = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        notes_card.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 8))
        notes_card.grid_rowconfigure(1, weight=1)
        notes_card.grid_columnconfigure(0, weight=1)
        tk.Label(notes_card, text="RELEASE NOTES", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent2"]).grid(row=0, column=0, sticky="w", padx=12, pady=(8, 4))
        notes_wrap, notes_txt = self._make_themed_log_box(notes_card, font=("Segoe UI", 9))
        notes_wrap.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))

        # Live download/apply progress
        prog_box = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        prog_box.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 10))
        prog_box.grid_columnconfigure(0, weight=1)
        status_var = tk.StringVar(value="Ready")
        tk.Label(prog_box, textvariable=status_var, font=("Consolas", 8), bg=C["card"], fg=C["sub"], anchor="w").grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        pbar = LiveProgressBar(prog_box, C, height=8)
        pbar.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))
        pbar.set_progress(0.0)

        # Action footer
        foot = tk.Frame(dlg, bg=C["bg"])
        foot.grid(row=4, column=0, sticky="ew", padx=16, pady=(0, 14))

        def _set_notes(text_body: str):
            try:
                if not notes_txt.winfo_exists():
                    return
                notes_txt.config(state="normal")
                notes_txt.delete("1.0", "end")
                notes_txt.insert("1.0", text_body or "No release notes provided.")
                notes_txt.config(state="disabled")
            except tk.TclError:
                pass

        def _open_gh():
            info = state.get("info") or {}
            webbrowser.open(str(info.get("release_url") or RELEASES_PAGE_URL))

        def _on_close_dlg():
            cancel_ev.set()
            try:
                dlg.destroy()
            except tk.TclError:
                pass

        dlg.protocol("WM_DELETE_WINDOW", _on_close_dlg)

        btn_gh = self._big_btn(foot, "Open on GitHub", _open_gh, bg=C["tag"], fg=C["text"], padx=11, pady=7, font=("Segoe UI", 8, "bold"))
        btn_gh.pack(side="left", padx=(0, 6))

        btn_skip = self._big_btn(
            foot,
            "Skip Version",
            lambda: (self._dismiss_update_banner(skip_version=True), _on_close_dlg()),
            bg=C["tag"],
            fg=C["sub"],
            padx=11,
            pady=7,
            font=("Segoe UI", 8),
        )
        btn_skip.pack(side="left")

        btn_install = self._big_btn(
            foot,
            "Download & Install Update",
            lambda: _start_install(),
            bg=C["accent"],
            fg=C["btn_fg_dark"],
            hover=C["accent_hover"],
            padx=14,
            pady=7,
            font=("Segoe UI", 9, "bold"),
        )
        btn_install.pack(side="right", padx=(6, 0))

        btn_close = self._big_btn(foot, "Close", _on_close_dlg, bg=C["tag"], fg=C["text"], padx=12, pady=7, font=("Segoe UI", 8, "bold"))
        btn_close.pack(side="right")

        def _render_info(info: dict | None):
            state["info"] = info
            if not isinstance(info, dict) or not info.get("ok"):
                err = (info or {}).get("error", "Not checked yet")
                title_var.set("Unable to Check Updates")
                ver_var.set(f"Current: {VERSION}")
                _set_notes(f"Could not fetch release details from GitHub ({GITHUB_REPO}).\n\nDetails: {err}")
                status_var.set("Check your internet connection and try again.")
                btn_install.configure(text="Check Again", state="normal", command=_refresh_now)
                btn_skip.pack_forget()
                return
            latest = str(info.get("latest_version") or VERSION)
            if info.get("update_available"):
                mode = "Windows EXE (SHA-256 verified)" if getattr(sys, "frozen", False) else "Python Source (safe whitelist)"
                title_var.set(f"Update Available: TelegramBackup {latest}")
                ver_var.set(f"{VERSION}  →  {latest}")
                _set_notes(str(info.get("release_notes") or f"New release {latest} is ready on GitHub."))
                status_var.set(f"Ready: {mode} — all settings preserved.")
                btn_install.configure(text="Download & Install Update", state="normal", command=_start_install)
                if not btn_skip.winfo_ismapped():
                    btn_skip.pack(side="left")
            else:
                title_var.set("TelegramBackup is Up to Date")
                ver_var.set(f"Running {VERSION}")
                _set_notes(str(info.get("release_notes") or f"You are running the latest version ({VERSION})."))
                status_var.set(f"Latest release on GitHub: {latest}")
                btn_install.configure(text="Check Again", state="normal", command=_refresh_now)
                btn_skip.pack_forget()

        def _refresh_now():
            if state["updating"]:
                return
            title_var.set("Checking GitHub Releases…")
            status_var.set("Contacting github.com…")
            btn_install.configure(state="disabled")

            def _w():
                res = check_for_updates(VERSION)
                def _apply():
                    self._on_update_check_done(res, silent=True)
                    try:
                        if dlg.winfo_exists():
                            _render_info(res)
                    except tk.TclError:
                        pass
                self._post_ui(_apply)

            threading.Thread(target=_w, daemon=True).start()

        def _relaunch_source_app():
            try:
                script_path = os.path.abspath(__file__)
                subprocess.Popen([sys.executable, script_path], cwd=os.path.dirname(script_path))
            except Exception as exc:
                self._log(f"⚠️  Auto-relaunch failed: {exc}", "warn")
            self._full_quit()

        def _start_install():
            info = state.get("info")
            if state["updating"] or not isinstance(info, dict) or not info.get("update_available"):
                return
            state["updating"] = True
            btn_install.configure(state="disabled", text="Updating…")
            btn_skip.configure(state="disabled")
            self._save()
            app_dir = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))

            def _prog(pct: float, msg: str):
                def _ui():
                    try:
                        if dlg.winfo_exists():
                            pbar.set_progress(pct)
                            status_var.set(msg)
                    except tk.TclError:
                        pass
                self._post_ui(_ui)

            def _worker():
                try:
                    res = prepare_and_launch_update(
                        info,
                        app_dir=app_dir,
                        progress_cb=_prog,
                        cancel_event=cancel_ev,
                    )
                    outcome = {
                        "ok": True,
                        "needs_exit": bool(res.get("needs_exit", True)),
                        "message": f"Updated to {res.get('version') or info.get('latest_version', 'latest')} — restarting…",
                        "error": "",
                    }
                except Exception as exc:
                    outcome = {"ok": False, "needs_exit": False, "message": "", "error": str(exc)}

                def _done():
                    state["updating"] = False
                    try:
                        if not dlg.winfo_exists():
                            return
                    except tk.TclError:
                        return
                    if outcome.get("ok"):
                        pbar.set_progress(1.0)
                        status_var.set(str(outcome.get("message") or "Update installed!"))
                        self._log(f"✅  {outcome.get('message', 'Update installed')}", "done")
                        if outcome.get("needs_exit"):
                            btn_close.configure(state="disabled")
                            self.after(700, self._full_quit)
                        else:
                            self._show_toast("Update applied — click Restart Now", "done")
                            btn_install.configure(text="Restart Now", state="normal", command=_relaunch_source_app)
                    else:
                        pbar.set_progress(0.0)
                        err_msg = str(outcome.get("error") or "Update failed")
                        status_var.set(f"Error: {err_msg}")
                        self._log(f"❌  Auto-update failed: {err_msg}", "err")
                        btn_install.configure(text="Retry Update", state="normal", command=_start_install)
                        btn_skip.configure(state="normal")

                self._post_ui(_done)

            threading.Thread(target=_worker, daemon=True).start()

        dlg._update_title_var = title_var
        dlg._update_status_var = status_var
        dlg._update_render = _render_info
        self._last_update_dlg = dlg

        if isinstance(self._update_info, dict):
            _render_info(self._update_info)
        else:
            _refresh_now()

    # ── Backup engine & filtering helpers ─────────────────────────────────────

    def _get_exts(self):
        if self.v_all_files.get():
            return []
        exts = []
        for cat, var in self.v_cats.items():
            if var.get():
                exts.extend(FILE_CATS[cat])
        exts.extend(parse_extensions(self.v_custom_exts.get()))
        return list(set(exts))

    def _build_file_filter(self) -> FileFilter:
        min_kb = safe_int(self.v_min_size_kb.get(), 0, 0)
        max_mb = safe_int(self.v_max_size_mb.get(), 0, 0)
        max_age = safe_int(self.v_max_age_days.get(), 0, 0)
        return FileFilter(
            exts=self._get_exts(),
            smart_ignore=self.v_smart_ignore.get(),
            ignore_patterns=parse_ignore_patterns(self.v_ignore_patterns.get()),
            min_size_bytes=min_kb * 1024,
            max_size_bytes=max_mb * 1024 * 1024,
            max_age_days=max_age,
        )

    def _current_limit(self):
        custom = self.v_custom_bandwidth.get().strip()
        if custom:
            return parse_limit(custom)
        return safe_int(self.v_bandwidth.get(), 0, 0)

    def _stability_delay(self):
        return safe_float(self.v_stability_delay.get(), 2.0, 0.2, 60.0)

    def _apply_limit_choice(self, value):
        self.v_bandwidth.set(str(parse_limit(value)))
        lim = self._current_limit()
        self.limiter.set_limit(lim)
        self.v_limit_badge.set(f"Limit: {format_limit(lim)}")
        self._log(f"Network limit: {format_limit(lim)}", "sub")

    def _refresh_dash_coverage_bar(self):
        bar = getattr(self, "_dash_cov_bar", None)
        if not bar:
            return
        try:
            if not bar.winfo_exists():
                return
            C = self.C
            pct = max(0.0, min(100.0, float(getattr(self, "_overall_coverage_pct", 0.0) or 0.0)))
            ready = bool(getattr(self, "_overall_coverage_ready", False))
            ratio = pct / 100.0 if ready else 0.0
            fill_c = C["done"] if (ready and pct >= 99.9) else (C["accent2"] if ready else C["border"])
            draw_capsule_bar(bar, ratio, C["prog_bg"], fill_c)
        except tk.TclError:
            pass

    def _cycle_quick_speed(self):
        cur = format_limit(self._current_limit())
        try:
            idx = QUICK_SPEED_PRESETS.index(cur)
            nxt = QUICK_SPEED_PRESETS[(idx + 1) % len(QUICK_SPEED_PRESETS)]
        except ValueError:
            nxt = QUICK_SPEED_PRESETS[0]
        self.v_custom_bandwidth.set("")
        self.v_limit_label.set(nxt)
        self._apply_limit_choice(nxt)
        self._save()
        btn = getattr(self, "_dash_speed_btn", None)
        try:
            if btn and btn.winfo_exists():
                lim = self._current_limit()
                btn.configure(
                    text=f"⚡ {nxt}",
                    fg=self.C["accent"] if lim > 0 else self.C["text"],
                )
        except tk.TclError:
            pass

    def _cycle_queue_priority(self):
        modes = [m for _lbl, m in QUEUE_PRIORITY_CHOICES]
        cur = parse_queue_priority(self.v_queue_priority_label.get())
        nxt = modes[(modes.index(cur) + 1) % len(modes)]
        nxt_lbl = format_queue_priority(nxt)
        self.v_queue_priority_label.set(nxt_lbl)
        if self.uploader and hasattr(self.uploader, "set_priority_mode"):
            self.uploader.set_priority_mode(nxt)
        if self.drive_uploader and hasattr(self.drive_uploader, "set_priority_mode"):
            self.drive_uploader.set_priority_mode(nxt)
        self._save()
        prio_tag = {"fifo": "📶 FIFO", "smallest": "📶 Smallest", "largest": "📶 Largest"}.get(nxt, "📶 FIFO")
        btn = getattr(self, "_dash_prio_btn", None)
        try:
            if btn and btn.winfo_exists():
                btn.configure(
                    text=prio_tag,
                    fg=self.C["purple"] if nxt != "fifo" else self.C["sub"],
                    font=("Segoe UI", 8, "bold" if nxt != "fifo" else "normal"),
                )
        except tk.TclError:
            pass
        self._log(f"📶  Upload queue order set to {nxt_lbl}.", "accent2")
        self._show_toast(f"Queue order: {nxt_lbl}", "info")
        if self.cur_step == 8:
            self._build_sidebar()

    def _cycle_upload_delay(self):
        vals = [s for _lbl, s in UPLOAD_DELAY_CHOICES]
        cur = parse_upload_delay_seconds(self.v_upload_delay_label.get())
        idx = vals.index(cur) if cur in vals else 0
        nxt = vals[(idx + 1) % len(vals)]
        nxt_lbl = format_upload_delay(nxt)
        self.v_upload_delay_label.set(nxt_lbl)
        for w_h in getattr(self, "_watchers", []):
            w_h.upload_delay = float(nxt)
        self._save()
        self._log(f"⏳  New-file upload grace delay set to {nxt_lbl}.", "accent2")
        self._show_toast(f"Upload grace delay: {nxt_lbl}", "info")
        if self._active_tab == "main" and self.cur_step == 8:
            self._render_page()

    def _current_quota_mb(self) -> int:
        custom = self.v_custom_quota.get().strip()
        if custom:
            return parse_data_quota(custom)
        return parse_data_quota(self.v_daily_quota_mb.get())

    def _apply_quota_choice(self, value: str):
        self.v_custom_quota.set("")
        mb = parse_data_quota(value)
        self.v_daily_quota_mb.set(str(mb))
        self.v_daily_quota_label.set(format_data_quota(mb))
        self._save()
        self._check_daily_quota_now()
        self._refresh_dashboard_quota_meter()
        self._log(f"📊  Daily upload quota: {format_data_quota(mb)}", "sub")

    def _cycle_daily_quota(self):
        cur_mb = self._current_quota_mb()
        try:
            idx = DAILY_QUOTA_PRESETS.index(cur_mb)
            nxt_mb = DAILY_QUOTA_PRESETS[(idx + 1) % len(DAILY_QUOTA_PRESETS)]
        except ValueError:
            nxt_mb = DAILY_QUOTA_PRESETS[0]
        nxt_lbl = format_data_quota(nxt_mb)
        self.v_custom_quota.set("")
        self.v_daily_quota_mb.set(str(nxt_mb))
        self.v_daily_quota_label.set(nxt_lbl)
        self._save()
        self._check_daily_quota_now()
        self._refresh_dashboard_quota_meter()
        btn = getattr(self, "_dash_quota_btn", None)
        try:
            if btn and btn.winfo_exists():
                btn.configure(
                    text=f"📊 Quota: {nxt_lbl}",
                    fg=self.C["warn"] if nxt_mb > 0 else self.C["sub"],
                    font=("Segoe UI", 8, "bold" if nxt_mb > 0 else "normal"),
                )
        except tk.TclError:
            pass
        self._log(f"📊  Daily upload quota set to {nxt_lbl}.", "accent2")
        self._show_toast(f"Daily quota: {nxt_lbl}", "info")

    def _refresh_dashboard_quota_meter(self):
        row = getattr(self, "_dash_quota_row", None)
        if not row:
            return
        try:
            if not row.winfo_exists():
                return
        except tk.TclError:
            return
        for w in row.winfo_children():
            w.destroy()
        q_mb = self._current_quota_mb()
        if q_mb <= 0:
            row.pack_forget()
            return
        C = self.C
        snap = self.stats.snapshot()
        used_b = int(snap.get("data", {}).get("today", {}).get("bytes", 0) or 0)
        q_info = evaluate_daily_quota(used_b, q_mb, overridden_date=self._quota_override_date)
        row.pack(fill="x", padx=10, pady=(0, 8))
        top = tk.Frame(row, bg=C["card"])
        top.pack(fill="x")
        st_lbl = "Overridden" if q_info["overridden"] else ("Reached" if q_info["reached"] else f"{q_info['pct'] * 100:.0f}%")
        tk.Label(top, text="DAILY QUOTA", font=("Segoe UI", 7, "bold"), bg=C["card"], fg=C["sub"]).pack(side="left")
        tk.Label(
            top,
            text=f"{format_bytes(q_info['used_bytes'])} / {format_data_quota(q_mb)} ({st_lbl})",
            font=("Consolas", 8, "bold"),
            bg=C["card"],
            fg=C["err"] if q_info["paused"] else (C["warn"] if q_info["pct"] >= 0.8 else C["purple"]),
        ).pack(side="right")
        bar = tk.Canvas(row, bg=C["prog_bg"], height=6, bd=0, highlightthickness=0)
        bar.pack(fill="x", pady=(3, 0))
        fill_c = C["err"] if q_info["paused"] else (C["warn"] if q_info["pct"] >= 0.8 else C["purple"])
        bar.bind(
            "<Configure>",
            lambda e, c=bar, p=q_info["pct"], fc=fill_c, tc=C["prog_bg"]: draw_capsule_bar(
                c, p, tc, fc, width=e.width, height=e.height
            ),
        )
        draw_capsule_bar(bar, q_info["pct"], C["prog_bg"], fill_c)

    def _apply_split_chunk_choice(self, value: str):
        mb = clamp_split_chunk_mb(value)
        self.v_split_chunk_mb.set(str(mb))
        self.v_split_chunk_label.set(f"{mb} MB")
        if self.uploader is not None:
            self.uploader.split_chunk_mb = mb
        self._save()
        self._log(f"🧩  Telegram split chunk size set to {mb} MB.", "sub")
        self._show_toast(f"Split chunk size: {mb} MB", "info")

    def _toggle_split_large_files(self):
        new_val = not bool(self.v_split_large_files.get())
        self.v_split_large_files.set(new_val)
        if self.uploader is not None:
            self.uploader.split_large_files = new_val
        self._save()
        self._log(f"🧩  Telegram Large-File Auto-Split (>50 MB) {'enabled' if new_val else 'disabled'}.", "accent2")
        self._show_toast(f"Auto-Split >50 MB: {'ON' if new_val else 'OFF'}", "done" if new_val else "info")
        self._render_page()

    def _toggle_drive_mirror_folders(self):
        new_val = not bool(self.v_drive_mirror_folders.get())
        self.v_drive_mirror_folders.set(new_val)
        if self.drive_uploader is not None:
            self.drive_uploader.mirror_folders = new_val
            self.drive_uploader.watch_folders = list(self.watch_folders)
        self._save()
        self._log(f"🗂️  Google Drive Folder Mirroring {'enabled' if new_val else 'disabled'}.", "accent2")
        self._show_toast(f"Drive Folder Mirroring: {'ON' if new_val else 'OFF'}", "done" if new_val else "info")
        self._render_page()

    def _toggle_dash_log_errors(self):
        cur = not bool(self._dash_log_errors_only.get())
        self._dash_log_errors_only.set(cur)
        btn = getattr(self, "_dash_log_err_btn", None)
        C = self.C
        try:
            if btn and btn.winfo_exists():
                bg = C["err"] if cur else C["tag"]
                fg = "white" if cur else C["sub"]
                btn.configure(
                    text="⚠ Errors Only" if cur else "All Events",
                    bg=bg,
                    fg=fg,
                    font=("Segoe UI", 8, "bold" if cur else "normal"),
                )
                btn._base_bg = bg
                btn._hover_bg = "#ef4444" if cur else C["hover"]
        except tk.TclError:
            pass
        self._repopulate_log()

    def _sync_limiter_pause(self):
        effective = bool(self.paused or self._quiet_paused or self._quota_paused or self._snooze_paused or self._power_paused)
        self.limiter.set_paused(effective)

    def _snooze_backup(self, minutes: int):
        mins = parse_snooze_minutes(minutes)
        if mins <= 0:
            self._cancel_snooze()
            return
        if not self.running:
            self._log("⚠  Start backup before snoozing.", "warn")
            self._show_toast("Start backup first to snooze", "warn")
            return
        self._snooze_until = time.time() + mins * 60
        self._snooze_paused = True
        self._sync_limiter_pause()
        snz = evaluate_snooze_state(self._snooze_until)
        self.v_status.set(f"Snoozed ({snz['remaining_label']})")
        self._refresh_snooze_button()
        self._refresh_status_colors()
        self._log(f"⏱️  Backups snoozed for {mins} min — auto-resumes automatically.", "warn")
        self._show_toast(f"Snoozed for {mins} min", "info", action_label="Resume Now", action_cmd=self._cancel_snooze)
        self._schedule_snooze_tick()

    def _cancel_snooze(self, silent: bool = False):
        if self._snooze_after_id is not None:
            try:
                self.after_cancel(self._snooze_after_id)
            except tk.TclError:
                pass
            self._snooze_after_id = None
        was_snoozed = self._snooze_paused or self._snooze_until is not None
        self._snooze_until = None
        self._snooze_paused = False
        self._sync_limiter_pause()
        if self.running and not self.paused and not self._quiet_paused and not self._quota_paused:
            self.v_status.set("Watching…")
        self._refresh_snooze_button()
        self._refresh_status_colors()
        if was_snoozed and not silent:
            self._log("▶  Snooze ended — uploads resumed.", "done")
            self._show_toast("Snooze cancelled — watching live", "done")

    def _refresh_snooze_button(self):
        btn = getattr(self, "btn_snooze", None)
        if not btn:
            return
        try:
            if not btn.winfo_exists():
                return
            C = self.C
            if self._snooze_paused:
                snz = evaluate_snooze_state(self._snooze_until)
                btn.configure(text=f"⏱️ {snz['remaining_label']} ▾", bg=C["warn"], fg=C["btn_fg_dark"])
            else:
                btn.configure(text="⏱️ Snooze ▾", bg=C["tag"], fg=C["text"])
        except tk.TclError:
            pass

    def _schedule_snooze_tick(self):
        if self._snooze_after_id is not None:
            try:
                self.after_cancel(self._snooze_after_id)
            except tk.TclError:
                pass
            self._snooze_after_id = None
        if self._snooze_until is None or not self.running:
            return
        try:
            self._snooze_after_id = self.after(1000, self._snooze_tick)
        except tk.TclError:
            pass

    def _snooze_tick(self):
        self._snooze_after_id = None
        if not self.running or self._snooze_until is None:
            self._snooze_paused = False
            self._snooze_until = None
            self._sync_limiter_pause()
            self._refresh_snooze_button()
            return
        snz = evaluate_snooze_state(self._snooze_until)
        if snz["expired"]:
            self._snooze_until = None
            self._snooze_paused = False
            self._sync_limiter_pause()
            if not self.paused and not self._quiet_paused and not self._quota_paused:
                self.v_status.set("Watching…")
            self._refresh_snooze_button()
            self._refresh_status_colors()
            self._log("⏰  Snooze timer finished — uploads resumed automatically.", "done")
            self._notify("Snooze ended", "TelegramBackup resumed watching automatically.")
            self._show_toast("Snooze finished — uploads resumed", "done")
            return
        self._snooze_paused = True
        if not self.paused and not self._quiet_paused and not self._quota_paused:
            self.v_status.set(f"Snoozed ({snz['remaining_label']})")
        self._refresh_snooze_button()
        self._refresh_dashboard_context()
        self._schedule_snooze_tick()

    def _override_daily_quota(self):
        if not self.running or not self._quota_paused:
            return
        self._quota_override_date = date.today().isoformat()
        self._quota_paused = False
        self._sync_limiter_pause()
        self.v_status.set("Backup Paused" if self.paused else ("Quiet Hours" if self._quiet_paused else "Watching… (Quota override)"))
        self._refresh_status_colors()
        self._refresh_dashboard_quota_meter()
        self._log("⚡  Daily upload quota overridden for today.", "accent2")
        self._show_toast("Daily quota overridden for today", "info")

    def _check_daily_quota_now(self):
        if not self.running:
            self._quota_paused = False
            return
        q_mb = self._current_quota_mb()
        snap = self.stats.snapshot()
        used_b = int(snap.get("data", {}).get("today", {}).get("bytes", 0) or 0)
        q_info = evaluate_daily_quota(used_b, q_mb, overridden_date=self._quota_override_date)
        if not q_info["enabled"]:
            self._quota_override_date = None
        elif self._quota_override_date and self._quota_override_date != date.today().isoformat():
            self._quota_override_date = None

        if q_info["paused"] and not self._quota_paused:
            self._quota_paused = True
            self._sync_limiter_pause()
            self.v_status.set(f"Daily Quota Reached ({format_data_quota(q_mb)})")
            self._refresh_status_colors()
            self._log(
                f"📊  Daily upload quota reached ({format_bytes(used_b)} / {format_data_quota(q_mb)}) — uploads paused until midnight.",
                "warn",
            )
        elif not q_info["paused"] and self._quota_paused:
            self._quota_paused = False
            self._sync_limiter_pause()
            if not self.paused and not self._quiet_paused and not self._snooze_paused:
                self.v_status.set("Watching…")
            self._refresh_status_colors()
            self._log("☀️  Daily upload quota cleared — uploads resumed.", "done")

    def _pause_resume(self):
        if not self.running:
            return
        if self._snooze_paused:
            self._cancel_snooze()
            return
        self.paused = not self.paused
        self._sync_limiter_pause()
        self.v_status.set(
            "Backup Paused"
            if self.paused
            else (
                "Quiet Hours"
                if self._quiet_paused
                else (f"Daily Quota Reached ({format_data_quota(self._current_quota_mb())})" if self._quota_paused else "Watching…")
            )
        )
        self._refresh_status_colors()
        self._log("⏸  Uploads paused." if self.paused else "▶  Uploads resumed.", "warn" if self.paused else "done")
        if hasattr(self, "btn_pause") and self.btn_pause.winfo_exists():
            self.btn_pause.config(
                text="▶  Resume" if self.paused else "⏸  Pause",
                bg=self.C["warn"] if self.paused else self.C["tag"],
                fg=self.C["btn_fg_dark"] if self.paused else self.C["text"],
            )
            self.btn_pause._base_bg = self.C["warn"] if self.paused else self.C["tag"]

    def _override_quiet_hours(self):
        if not self.running or not self._quiet_paused:
            return
        self._quiet_override = True
        self._quiet_paused = False
        self._sync_limiter_pause()
        self.v_status.set(
            "Backup Paused"
            if self.paused
            else (
                f"Daily Quota Reached ({format_data_quota(self._current_quota_mb())})"
                if self._quota_paused
                else "Watching… (Quiet override)"
            )
        )
        self._refresh_status_colors()
        self._log("☀️  Quiet Hours overridden for the current window.", "accent2")
        self._show_toast("Quiet Hours overridden until window ends", "info")

    def _check_quiet_hours_now(self):
        if not self.running:
            self._quiet_paused = False
            self._quiet_override = False
            return
        in_quiet = self.v_quiet_enabled.get() and is_in_quiet_hours(self.v_quiet_start.get(), self.v_quiet_end.get())
        if not in_quiet:
            self._quiet_override = False
        if in_quiet and not self._quiet_override and not self._quiet_paused:
            self._quiet_paused = True
            self._sync_limiter_pause()
            end_s = self.v_quiet_end.get().strip() or "07:00"
            self.v_status.set(f"Quiet Hours (until {end_s})")
            self._refresh_status_colors()
            self._log(f"🌙  Quiet Hours active — uploads paused until {end_s}.", "warn")
        elif (not in_quiet or self._quiet_override) and self._quiet_paused:
            self._quiet_paused = False
            self._sync_limiter_pause()
            if not self.paused and not self._quota_paused and not self._snooze_paused:
                self.v_status.set("Watching…")
                self._refresh_status_colors()
                self._log("☀️  Quiet Hours ended — uploads resumed.", "done")

    def _quiet_hours_tick(self):
        try:
            self._check_quiet_hours_now()
            self._check_daily_quota_now()
            self._check_power_guard_now()
            self._refresh_dashboard_context()
            self.after(15000, self._quiet_hours_tick)
        except tk.TclError:
            pass

    def _is_network_available(self):
        if not self.v_pause_offline.get():
            return True
        now = time.monotonic()
        try:
            interval = max(10, int(self.v_network_interval.get()))
        except (TypeError, ValueError):
            interval = 30
        if now - self.network_last_check < interval and self.network_last is not None:
            return self.network_last
        self.network_last_check = now
        self.network_last = network_available()
        return self.network_last

    def _network_tick(self):
        if not self.running:
            return
        threading.Thread(target=self._network_probe, daemon=True).start()
        try:
            interval = max(10, int(self.v_network_interval.get())) * 1000
        except (TypeError, ValueError):
            interval = 30000
        self.after(interval, self._network_tick)

    def _network_probe(self):
        previous = self.network_last
        current = self._is_network_available()
        if previous is False and current is True:
            self._notify("Internet restored", "The upload queue will resume automatically.")
        if previous is True and current is False:
            self._log("Offline — waiting for internet connection", "warn")
        if current != previous:
            self._post_ui(self._recompute_health_status)

    def _post_ui(self, callback, *args):
        self.ui_events.put((callback, args))

    def _poll_ui_events(self):
        try:
            for _ in range(150):
                callback, args = self.ui_events.get_nowait()
                callback(*args)
        except queue.Empty:
            pass
        except tk.TclError:
            return
        try:
            is_vis = self._is_window_visible()
            is_sleeping = bool(self.running and self.v_eco_mode.get() and self._eco_state == "sleeping")
            delay_ms = 650 if (not is_vis or is_sleeping) else 80
            self.after(delay_ms, self._poll_ui_events)
        except tk.TclError:
            pass

    def _set_status(self, text):
        self._post_ui(self._set_status_ui, text)

    def _set_status_ui(self, text):
        if self._quiet_paused or self._quota_paused or self._snooze_paused or self._power_paused:
            return
        self.v_status.set(truncate_middle(str(text), 46))

    def _notify(self, title, message):
        if not self.v_notifications.get():
            return
        try:
            if self.tray_icon:
                self.tray_icon.notify(message, title)
        except Exception:
            pass

    def _queue_key(self, path, destination):
        return f"{destination}::{path}"

    def _update_progress_bars(self, progress: float | None):
        self.current_progress = 0.0 if progress is None else max(0.0, min(1.0, float(progress)))
        self.v_progress_pct.set("—" if progress is None else f"{self.current_progress * 100:.0f}%")
        for attr in ("dash_progress", "act_progress"):
            bar = getattr(self, attr, None)
            try:
                if bar and bar.winfo_exists():
                    bar.set_progress(self.current_progress)
            except tk.TclError:
                pass

    def _on_queue_item(self, path, destination, status, progress=0.0, retries=0, detail=""):
        self._post_ui(self._queue_item_ui, path, destination, status, progress, retries, detail)

    def _queue_item_ui(self, path, destination, status, progress=0.0, retries=0, detail=""):
        key = self._queue_key(path, destination)
        old = self.queue_items.get(key, {})
        size = old.get("size", 0)
        if not size and os.path.exists(path):
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
        detail_text = str(detail or "").strip() or old.get("detail", "")
        item = {
            "path": path,
            "destination": destination,
            "status": status,
            "progress": progress,
            "retries": retries,
            "size": size,
            "source": str(Path(path).parent),
            "detail": detail_text,
            "updated_at": datetime.now().strftime("%H:%M:%S"),
        }
        self.queue_items[key] = item
        is_new = key not in self.queue_order
        if is_new:
            self.queue_order.append(key)
        trimmed = False
        if len(self.queue_order) > 1000:
            self.queue_order = self.queue_order[-1000:]
            keep = set(self.queue_order)
            for stale in list(self.queue_items):
                if stale not in keep:
                    self.queue_items.pop(stale, None)
            trimmed = True

        if status == "Uploading":
            self._current_upload_path = path
            self.v_current.set(truncate_middle(os.path.basename(path), 48))
            self.v_destination.set(destination)
            self._current_item_size = size
            self._update_progress_bars(progress)
            rem = max(0.0, size * (1.0 - self.current_progress))
            self.v_eta.set(estimate_eta(rem, self._last_bps))
        elif status == "Completed":
            if old.get("status") != "Completed":
                self.stats.record_upload(item["size"], filename=path, destination=destination, file_path=path)
            if self._current_upload_path == path or self.v_current.get() == os.path.basename(path):
                self._update_progress_bars(1.0)
                self.v_eta.set("")
        elif status == "Error":
            if old.get("status") != "Error":
                self.stats.record_destination_error(destination)
            self._recompute_health_status()

        if status in {"Completed", "Error", "Duplicate", "Skipped", "Removed"} and path in self._staged_archives:
            rem_dests = self._staged_archives.get(path)
            if isinstance(rem_dests, set):
                rem_dests.discard(destination)
                if not rem_dests:
                    self._staged_archives.pop(path, None)
                    def _rm_zip(zp=path):
                        try:
                            if os.path.isfile(zp):
                                os.unlink(zp)
                        except OSError:
                            pass
                    threading.Thread(target=_rm_zip, daemon=True).start()

        q_sum = summarize_queue_items(self.queue_items)
        pending = q_sum["pending"]
        self.v_queue.set(str(pending))
        self.v_queue_badge.set(str(pending) if pending > 0 else "")
        if status != "Error":
            self._recompute_health_status()
        if pending == 0 and status in {"Completed", "Error", "Duplicate", "Skipped", "Removed"}:
            self._current_upload_path = ""
            self.v_current.set("Idle — watching for new files" if self.running else "Idle")
            self._current_item_size = 0
            self.v_eta.set("")
            self._update_progress_bars(0.0)
        snap = self.stats.snapshot()
        self.v_today_data.set(format_bytes(snap["data"].get("today", {}).get("bytes", 0)))
        self.v_summary.set(f"Queue: {pending}  •  Speed: {self.v_speed.get()}  •  Health: {self.v_health.get()}")
        if status == "Completed":
            self._check_daily_quota_now()
            self._refresh_dashboard_quota_meter()

        # Incremental Treeview update (respecting active search/status/dest filters & sorting)
        tree = getattr(self, "queue_tree", None)
        try:
            if tree and tree.winfo_exists():
                has_filter = (
                    bool(self._queue_search.get().strip())
                    or self._queue_status_filter.get() != "All"
                    or self._queue_dest_filter.get() not in {"", "All", "All Destinations"}
                    or bool(self._queue_sort_col)
                )
                pct = format_queue_progress_cell(progress, status)
                vals = (os.path.basename(path), format_bytes(size), item["source"], destination, status, pct, retries)
                if trimmed or has_filter:
                    self._repopulate_queue()
                elif tree.exists(key):
                    idx = tree.index(key)
                    tree.item(key, values=vals, tags=self._queue_row_tags(status, idx))
                    if key in tree.selection():
                        self._on_queue_select()
                    self._update_queue_empty_overlay(len(tree.get_children()))
                else:
                    idx = len(tree.get_children())
                    tree.insert("", "end", iid=key, values=vals, tags=self._queue_row_tags(status, idx))
                    self._update_queue_empty_overlay(idx + 1)
        except tk.TclError:
            pass
        self._refresh_queue_summary()

    def _refresh_queue_summary(self, shown_count: int | None = None):
        q_sum = summarize_queue_items(self.queue_items)
        tree = getattr(self, "queue_tree", None)
        if shown_count is None:
            try:
                shown_count = len(tree.get_children()) if (tree and tree.winfo_exists()) else q_sum["total"]
            except tk.TclError:
                shown_count = q_sum["total"]
        parts = [f"Showing {shown_count}/{q_sum['total']}"]
        if q_sum["pending"]:
            parts.append(f"{q_sum['pending']} pending ({format_bytes(q_sum['pending_bytes'])})")
        if q_sum["errors"]:
            parts.append(f"{q_sum['errors']} failed")
        self._queue_summary_var.set("  •  ".join(parts))
        pill_counts = {
            "All": q_sum["total"],
            "Active": q_sum["pending"],
            "Completed": q_sum["completed"],
            "Errors": q_sum["errors"],
            "Skipped": q_sum["skipped"],
        }
        for pill, btn in getattr(self, "_queue_filter_btns", {}).items():
            try:
                if btn and btn.winfo_exists():
                    cnt = pill_counts.get(pill, 0)
                    btn.configure(text=f"{pill} ({cnt})" if cnt else pill)
            except tk.TclError:
                pass

    def _configure_queue_tags(self):
        tree = getattr(self, "queue_tree", None)
        if not tree:
            return
        C = self.C
        try:
            tree.tag_configure("even", background=C["bg"])
            tree.tag_configure("odd", background=C["odd_row"])
            tree.tag_configure("st_Uploading", foreground=C["accent"])
            tree.tag_configure("st_Completed", foreground=C["done"])
            tree.tag_configure("st_Error", foreground=C["err"])
            tree.tag_configure("st_Retrying", foreground=C["warn"])
            tree.tag_configure("st_Paused", foreground=C["warn"])
            tree.tag_configure("st_Skipped", foreground=C["sub"])
            tree.tag_configure("st_Duplicate", foreground=C["sub"])
            tree.tag_configure("st_Removed", foreground=C["sub"])
            tree.tag_configure("st_Waiting", foreground=C["text"])
        except tk.TclError:
            pass

    def _queue_row_tags(self, status: str, row_idx: int) -> tuple[str, str]:
        zebra = "odd" if (row_idx % 2) else "even"
        st_tag = f"st_{status}" if status in {
            "Uploading", "Completed", "Error", "Retrying", "Paused", "Skipped", "Duplicate", "Removed", "Waiting"
        } else "st_Waiting"
        return (zebra, st_tag)

    def _on_queue_right_click(self, event):
        tree = getattr(self, "queue_tree", None)
        if not tree:
            return
        row_id = tree.identify_row(event.y)
        if row_id:
            if row_id not in tree.selection():
                tree.selection_set(row_id)
        if not tree.selection():
            return
        C = self.C
        menu = tk.Menu(
            self,
            tearoff=0,
            bg=C["card"],
            fg=C["text"],
            activebackground=C["active_nav"],
            activeforeground=C["accent"],
            relief="flat",
            bd=0,
        )
        menu.add_command(label="📂  Open Containing Folder", command=self._open_selected_queue_folder)
        menu.add_command(label="⚡  Prioritize Next", command=self._prioritize_selected)
        menu.add_command(label="🔄  Retry Selected Failed", command=self._retry_selected)
        menu.add_command(label="🔁  Forget & Re-Upload", command=self._forget_and_reupload_selected)
        menu.add_command(label="📋  Copy File Path", command=self._copy_selected_queue_path)
        menu.add_command(label="🚫  Ignore File / Extension Pattern", command=self._ignore_selected_queue_pattern)
        menu.add_separator()
        menu.add_command(label="🗑  Remove from Queue", command=self._remove_selected)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _open_selected_queue_folder(self):
        tree = getattr(self, "queue_tree", None)
        if not tree or not tree.selection():
            return
        item = self.queue_items.get(tree.selection()[0])
        if not item:
            return
        folder = item.get("source") or str(Path(item.get("path", "")).parent)
        if not open_in_explorer(folder):
            messagebox.showwarning("Folder not found", f"Could not open:\n{folder}")

    def _prioritize_selected(self):
        tree = getattr(self, "queue_tree", None)
        if not tree or not tree.selection():
            return
        promoted = 0
        for key in tree.selection():
            item = self.queue_items.get(key)
            if not item or item.get("status") not in {"Waiting", "Paused", "Retrying"}:
                continue
            path = item.get("path", "")
            dest = item.get("destination", "Telegram")
            sink = self.uploader if dest == "Telegram" else self.drive_uploader
            if sink and hasattr(sink, "promote") and sink.promote(path):
                item["detail"] = f"Prioritized next ({dest})"
                promoted += 1
        if promoted:
            self._repopulate_queue()
            self._log(f"⚡  Prioritized {promoted} queued item(s) to upload next.", "accent")
            self._show_toast(f"Prioritized {promoted} item(s) next", "done")
        else:
            self._show_toast("Select Waiting/Paused items to prioritize", "info")

    def _copy_selected_queue_path(self):
        tree = getattr(self, "queue_tree", None)
        if not tree or not tree.selection():
            return
        item = self.queue_items.get(tree.selection()[0])
        if item and item.get("path"):
            self.clipboard_clear()
            self.clipboard_append(item["path"])
            self.update_idletasks()
            self._show_toast("File path copied to clipboard", "done")

    def _ignore_selected_queue_pattern(self):
        tree = getattr(self, "queue_tree", None)
        if not tree or not tree.selection():
            return
        item = self.queue_items.get(tree.selection()[0])
        if not item or not item.get("path"):
            return
        name = os.path.basename(item["path"])
        ext = Path(name).suffix.lower()
        pattern = f"*{ext}" if ext else name
        existing = parse_ignore_patterns(self.v_ignore_patterns.get())
        if pattern not in existing:
            existing.append(pattern)
            self.v_ignore_patterns.set(", ".join(existing))
            self._save()
            self._log(f"🚫  Added '{pattern}' to custom ignore patterns.", "warn")
            self._show_toast(f"Ignored pattern '{pattern}'", "warn")
        else:
            self._log(f"ℹ️  Pattern '{pattern}' is already ignored.", "sub")

    def _reset_queue_filters(self):
        self._queue_search.set("")
        self._queue_dest_filter.set("All Destinations")
        self._set_queue_status_filter("All")

    def _update_queue_empty_overlay(self, shown_count: int):
        overlay = getattr(self, "_queue_empty_overlay", None)
        if not overlay:
            return
        try:
            if not overlay.winfo_exists():
                return
            if shown_count > 0:
                overlay.place_forget()
                return
            has_filter = (
                bool(self._queue_search.get().strip())
                or self._queue_status_filter.get() != "All"
                or self._queue_dest_filter.get() not in {"", "All", "All Destinations"}
            )
            reset_btn = getattr(self, "_queue_reset_btn", None)
            if has_filter and self.queue_items:
                self._queue_empty_title_var.set("No matching queue items")
                self._queue_empty_sub_var.set("Adjust your search, destination, or status filter to see items.")
                if reset_btn and reset_btn.winfo_exists():
                    reset_btn.pack(pady=(10, 0))
            else:
                self._queue_empty_title_var.set("Queue is empty")
                self._queue_empty_sub_var.set("New, modified, or scanned files will appear here with live progress.")
                if reset_btn and reset_btn.winfo_exists():
                    reset_btn.pack_forget()
            overlay.place(relx=0.5, rely=0.5, anchor="center")
        except tk.TclError:
            pass

    def _forget_and_reupload_selected(self):
        tree = getattr(self, "queue_tree", None)
        if not tree or not tree.selection():
            return
        targets = []
        for key in tree.selection():
            item = self.queue_items.get(key)
            if item and item.get("path"):
                targets.append((item["path"], item.get("destination", "Telegram")))
        if not targets:
            return

        def worker():
            tg_paths = {os.path.normcase(os.path.normpath(p)) for p, d in targets if d == "Telegram"}
            gd_paths = {os.path.normcase(os.path.normpath(p)) for p, d in targets if d == "Google Drive"}
            if tg_paths:
                tg_keys = {
                    k for k in load_hist(HISTORY_FILE)
                    if os.path.normcase(os.path.normpath(parse_history_record(k, "Telegram")["path"])) in tg_paths
                }
                if tg_keys:
                    remove_history_keys(HISTORY_FILE, tg_keys)
                if self.uploader and hasattr(self.uploader, "history"):
                    with self.uploader.history._lock:
                        in_mem = {
                            k for k in self.uploader.history._items
                            if os.path.normcase(os.path.normpath(parse_history_record(k, "Telegram")["path"])) in tg_paths
                        }
                    if in_mem:
                        self.uploader.history.remove_keys(in_mem)
            if gd_paths:
                try:
                    from drive_backup import DRIVE_HISTORY_FILE
                    gd_keys = {
                        k for k in load_hist(DRIVE_HISTORY_FILE)
                        if os.path.normcase(os.path.normpath(parse_history_record(k, "Google Drive")["path"])) in gd_paths
                    }
                    if gd_keys:
                        remove_history_keys(DRIVE_HISTORY_FILE, gd_keys)
                except Exception:
                    pass
                if self.drive_uploader:
                    with self.drive_uploader._history_lock:
                        in_mem_gd = {
                            k for k in self.drive_uploader.uploaded
                            if os.path.normcase(os.path.normpath(parse_history_record(k, "Google Drive")["path"])) in gd_paths
                        }
                        self.drive_uploader.uploaded.difference_update(in_mem_gd)
                        self.drive_uploader._history_dirty = False

            def _requeue():
                requeued = 0
                for path, dest in targets:
                    if not os.path.isfile(path):
                        continue
                    self.cancelled_paths.discard(path)
                    sink = self.uploader if dest == "Telegram" else self.drive_uploader
                    if sink:
                        sink.enqueue(path, priority=True)
                        requeued += 1
                if requeued:
                    self._log(f"🔁  Forgot history and re-queued {requeued} item(s).", "accent2")
                else:
                    self._log("ℹ️  History record(s) cleared. Start backup to upload.", "sub")

            self._post_ui(_requeue)

        threading.Thread(target=worker, daemon=True).start()

    def _repopulate_queue(self):
        tree = getattr(self, "queue_tree", None)
        try:
            if not tree or not tree.winfo_exists():
                return
        except tk.TclError:
            return
        tree.delete(*tree.get_children())
        filtered = filter_queue_items(
            self.queue_items,
            self.queue_order,
            query=self._queue_search.get(),
            status_filter=self._queue_status_filter.get(),
            dest_filter=self._queue_dest_filter.get(),
        )
        ordered = sort_queue_items(filtered, self._queue_sort_col, self._queue_sort_desc)
        for idx, (key, item) in enumerate(ordered):
            pct = format_queue_progress_cell(item["progress"], item.get("status", ""))
            tree.insert(
                "", "end", iid=key,
                values=(
                    os.path.basename(item["path"]),
                    format_bytes(item["size"]),
                    item["source"],
                    item["destination"],
                    item["status"],
                    pct,
                    item["retries"],
                ),
                tags=self._queue_row_tags(item.get("status", "Waiting"), idx),
            )
        self._update_queue_empty_overlay(len(ordered))
        self._refresh_queue_summary(len(ordered))

    def _retry_all_failed(self, auto: bool = False):
        self._last_auto_retry_failed = time.monotonic()
        candidates = collect_retryable_failed_items(self.queue_items, check_exists=False)
        retried = 0
        for item in candidates:
            self.cancelled_paths.discard(item["path"])
            sink = self.uploader if item["destination"] == "Telegram" else self.drive_uploader
            if sink:
                sink.enqueue(item["path"])
                retried += 1
        if retried:
            self._recompute_health_status()
            prefix = "🩹  Auto-retrying" if auto else "🔄  Re-queued"
            self._log(f"{prefix} {retried} failed upload(s).", "accent2")
            if auto:
                self._show_toast(f"Auto-retrying {retried} failed upload(s)", "info")
        elif not auto:
            self._log("ℹ️  No failed items to retry.", "sub")

    def _retry_selected(self):
        tree = getattr(self, "queue_tree", None)
        if not tree:
            return
        for key in tree.selection():
            item = self.queue_items.get(key)
            if not item or item.get("status") != "Error":
                continue
            self.cancelled_paths.discard(item["path"])
            sink = self.uploader if item["destination"] == "Telegram" else self.drive_uploader
            if sink:
                sink.enqueue(item["path"])

    def _remove_selected(self):
        tree = getattr(self, "queue_tree", None)
        if not tree:
            return
        for key in tree.selection():
            item = self.queue_items.get(key)
            if item and item.get("status") in {"Waiting", "Retrying", "Paused", "Error"}:
                self.cancelled_paths.add(item["path"])
                self.queue_items.pop(key, None)
        self._repopulate_queue()

    def _clear_queue_by_status(self, status):
        for key, item in list(self.queue_items.items()):
            if item.get("status") == status:
                self.queue_items.pop(key, None)
        self._recompute_health_status()
        self._repopulate_queue()

    def _clear_all_activity(self):
        for item in self.queue_items.values():
            if item.get("status") in {"Waiting", "Retrying", "Paused"}:
                self.cancelled_paths.add(item["path"])
        self.queue_items.clear()
        self.queue_order.clear()
        self._recompute_health_status()
        self._repopulate_queue()

    def _export_queue_csv_ui(self):
        if not self.queue_items:
            messagebox.showinfo("Queue empty", "There are no queue items to export yet.")
            return
        path = filedialog.asksaveasfilename(
            title="Export Activity & Queue CSV",
            defaultextension=".csv",
            initialfile=f"telegrambackup_queue_{date.today().isoformat()}.csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            count = export_queue_csv(self.queue_items, self.queue_order, path)
            self._log(f"📊  Exported {count:,} queue item(s) to {os.path.basename(path)}", "done")
            self._show_toast(f"Exported {count:,} queue rows", "done")
            messagebox.showinfo("Export complete", f"Exported {count:,} queue row(s) to:\n{path}")
        except OSError as exc:
            self._log(f"❌  Queue CSV export failed: {exc}", "err")
            messagebox.showerror("Export failed", str(exc))

    def _open_history_inspector(self):
        """Open a non-blocking History Inspector to search, audit missing files, or selectively forget records."""
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("Backup History Inspector")
        dlg.geometry("820x540")
        dlg.minsize(640, 420)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 8))
        tk.Label(hdr, text="🔍  Backup History Inspector", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).pack(anchor="w")
        status_lbl = tk.Label(hdr, text="⏳  Loading history records…", font=("Segoe UI", 9), bg=C["bg"], fg=C["accent"])
        status_lbl.pack(anchor="w", pady=(2, 0))

        bar = tk.Frame(dlg, bg=C["bg"])
        bar.pack(fill="x", padx=20, pady=(4, 8))
        search_var = tk.StringVar()
        dest_var = tk.StringVar(value="All")
        tk.Label(bar, text="Search:", font=("Segoe UI", 9, "bold"), bg=C["bg"], fg=C["sub"]).pack(side="left", padx=(0, 6))
        s_box, _s_entry = self._make_search_box(bar, search_var, width=26)
        s_box.pack(side="left", padx=(0, 10))
        om = tk.OptionMenu(bar, dest_var, "All", "Telegram", "Google Drive", "Missing on disk")
        self._style_option_menu(om)
        om.pack(side="left")

        tree_frame = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        tree_frame.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)
        cols = ("name", "destination", "status", "meta", "path")
        tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="extended")
        for c_id, heading, w in [
            ("name", "File", 180),
            ("destination", "Destination", 100),
            ("status", "Local File", 100),
            ("meta", "Metadata", 145),
            ("path", "Full Path", 240),
        ]:
            tree.heading(c_id, text=heading)
            tree.column(c_id, width=w, anchor="w")
        tree.tag_configure("even", background=C["bg"], foreground=C["text"])
        tree.tag_configure("odd", background=C["odd_row"], foreground=C["text"])
        tree.tag_configure("st_missing", foreground=C["warn"])
        tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=sb.set)

        records_state = {"all": [], "by_iid": {}}
        prune_btn = None

        def _populate():
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            tree.delete(*tree.get_children())
            records_state["by_iid"].clear()
            filtered = filter_history_records(
                records_state["all"],
                query=search_var.get(),
                dest_filter=dest_var.get(),
            )
            for idx, rec in enumerate(filtered):
                iid = f"h_{idx}"
                records_state["by_iid"][iid] = rec
                zebra = "odd" if (idx % 2) else "even"
                exists = rec.get("exists", True)
                tags = (zebra,) if exists else (zebra, "st_missing")
                st_txt = "On disk" if exists else "Missing"
                tree.insert("", "end", iid=iid, values=(rec["name"], rec["destination"], st_txt, rec["meta"], rec["path"]), tags=tags)
            total = len(records_state["all"])
            missing_cnt = sum(1 for r in records_state["all"] if not r.get("exists", True))
            status_lbl.configure(
                text=f"Showing {len(filtered):,} of {total:,} tracked record(s)  •  {missing_cnt:,} missing on disk",
                fg=C["warn"] if missing_cnt else C["sub"],
            )
            if prune_btn is not None:
                try:
                    if prune_btn.winfo_exists():
                        prune_btn.configure(
                            text=f"🧹  Prune Missing ({missing_cnt})" if missing_cnt else "🧹  Prune Missing",
                            state="normal" if missing_cnt else "disabled",
                        )
                except tk.TclError:
                    pass

        def _load_async():
            try:
                from drive_backup import DRIVE_HISTORY_FILE
                gd_path = DRIVE_HISTORY_FILE
            except Exception:
                gd_path = None

            def _worker():
                recs = annotate_history_existence(load_history_records(HISTORY_FILE, gd_path))

                def _apply():
                    records_state["all"] = recs
                    _populate()

                self._post_ui(_apply)

            threading.Thread(target=_worker, daemon=True).start()

        def _remove_keys_async(tg_keys: set[str], gd_keys: set[str], verb: str = "Forgot"):
            def _worker():
                removed = 0
                if tg_keys:
                    removed += remove_history_keys(HISTORY_FILE, tg_keys)
                    if self.uploader and hasattr(self.uploader, "history"):
                        self.uploader.history.remove_keys(tg_keys)
                if gd_keys:
                    try:
                        from drive_backup import DRIVE_HISTORY_FILE
                        removed += remove_history_keys(DRIVE_HISTORY_FILE, gd_keys)
                    except Exception:
                        pass
                    if self.drive_uploader:
                        with self.drive_uploader._history_lock:
                            self.drive_uploader.uploaded.difference_update(gd_keys)
                            self.drive_uploader._history_dirty = False
                self._log(f"🧹  {verb} {removed:,} file record(s) from upload history.", "warn")
                self._post_ui(_load_async)
                self._post_ui(self._update_fc_async)
                self._post_ui(self._show_toast, f"{verb} {removed:,} history record(s)", "warn")

            threading.Thread(target=_worker, daemon=True).start()

        def _forget_selected():
            sel = tree.selection()
            if not sel:
                messagebox.showinfo("No selection", "Select one or more history records to forget.", parent=dlg)
                return
            if not messagebox.askyesno(
                "Forget selected files",
                f"Remove {len(sel)} record(s) from duplicate history?\n\n"
                "Source files on disk are NEVER modified or deleted. Those files will be eligible to upload again on the next scan.",
                parent=dlg,
            ):
                return
            tg_keys = {records_state["by_iid"][i]["raw_key"] for i in sel if i in records_state["by_iid"] and records_state["by_iid"][i]["destination"] == "Telegram"}
            gd_keys = {records_state["by_iid"][i]["raw_key"] for i in sel if i in records_state["by_iid"] and records_state["by_iid"][i]["destination"] == "Google Drive"}
            _remove_keys_async(tg_keys, gd_keys, verb="Forgot")

        def _prune_missing():
            tg_missing, gd_missing = find_missing_history_keys(records_state["all"])
            total_missing = len(tg_missing) + len(gd_missing)
            if total_missing == 0:
                messagebox.showinfo("History clean", "All tracked history records still exist on disk.", parent=dlg)
                return
            if not messagebox.askyesno(
                "Prune missing files",
                f"Remove {total_missing:,} orphaned history record(s) whose local files no longer exist on disk?\n\n"
                "Existing files and source folders are untouched.",
                parent=dlg,
            ):
                return
            _remove_keys_async(tg_missing, gd_missing, verb="Pruned missing")

        def _open_sel_folder():
            sel = tree.selection()
            if not sel or sel[0] not in records_state["by_iid"]:
                return
            folder = records_state["by_iid"][sel[0]]["folder"]
            if not open_in_explorer(folder):
                messagebox.showwarning("Folder not found", f"Could not open:\n{folder}", parent=dlg)

        search_var.trace_add("write", lambda *_: _populate())
        dest_var.trace_add("write", lambda *_: _populate())

        btn_row = tk.Frame(dlg, bg=C["bg"])
        btn_row.pack(fill="x", padx=20, pady=(0, 16))
        self._big_btn(btn_row, "🧹  Forget Selected", _forget_selected, bg=C["warn"], fg=C["btn_fg_dark"], padx=14, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 8))
        prune_btn = self._big_btn(btn_row, "🧹  Prune Missing", _prune_missing, bg=C["tag"], fg=C["warn"], padx=12, pady=8, font=("Segoe UI", 9, "bold"), state="disabled")
        prune_btn.pack(side="left", padx=(0, 8))
        self._big_btn(btn_row, "📂  Open Folder", _open_sel_folder, bg=C["tag"], fg=C["text"], padx=12, pady=8, font=("Segoe UI", 9)).pack(side="left", padx=(0, 8))
        self._big_btn(btn_row, "🔄  Refresh", _load_async, bg=C["tag"], fg=C["text"], padx=12, pady=8, font=("Segoe UI", 9)).pack(side="left")
        self._big_btn(btn_row, "Close", dlg.destroy, bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9)).pack(side="right")

        dlg._history_state = records_state
        dlg._history_tree = tree
        dlg._history_dest_var = dest_var
        dlg._history_search_var = search_var
        dlg._history_populate = _populate
        self._last_history_dlg = dlg
        _load_async()

    def _open_pending_explorer(self, folders: list[str] | None = None, title: str = "Pending Files Explorer"):
        """Inspect unbacked eligible files off-thread and selectively queue or ignore them."""
        target_folders = list(folders) if folders is not None else (
            [f for f in self.watch_folders if f not in self.paused_folders] or list(self.watch_folders)
        )
        if not target_folders:
            messagebox.showinfo("No folders", "Add at least one folder in Backup Sources first.")
            return
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title(title)
        dlg.geometry("860x560")
        dlg.minsize(680, 440)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)
        stop_ev = threading.Event()
        dlg.protocol("WM_DELETE_WINDOW", lambda: (stop_ev.set(), dlg.destroy()))

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 8))
        tk.Label(hdr, text=f"📋  {title}", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).pack(anchor="w")
        status_lbl = tk.Label(hdr, text="⏳  Scanning folders for pending files…", font=("Segoe UI", 9), bg=C["bg"], fg=C["accent"])
        status_lbl.pack(anchor="w", pady=(2, 0))

        bar = tk.Frame(dlg, bg=C["bg"])
        bar.pack(fill="x", padx=20, pady=(4, 8))
        search_var = tk.StringVar()
        dest_var = tk.StringVar(value="All")
        tk.Label(bar, text="Filter:", font=("Segoe UI", 9, "bold"), bg=C["bg"], fg=C["sub"]).pack(side="left", padx=(0, 6))
        s_box, _s_entry = self._make_search_box(bar, search_var, width=24)
        s_box.pack(side="left", padx=(0, 10))
        om = tk.OptionMenu(bar, dest_var, "All", "Telegram", "Google Drive", ">50 MB (TG Skip)")
        self._style_option_menu(om)
        om.pack(side="left")
        summary_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=summary_var, font=("Consolas", 8, "bold"), bg=C["bg"], fg=C["sub"]).pack(side="right")

        tree_frame = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        tree_frame.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)
        cols = ("name", "size", "category", "dest", "folder")
        tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="extended")
        for c_id, heading, w in [
            ("name", "File", 200),
            ("size", "Size", 88),
            ("category", "Category", 120),
            ("dest", "Pending For", 115),
            ("folder", "Folder", 270),
        ]:
            tree.heading(c_id, text=heading)
            tree.column(c_id, width=w, anchor="w")
        tree.tag_configure("even", background=C["bg"], foreground=C["text"])
        tree.tag_configure("odd", background=C["odd_row"], foreground=C["text"])
        tree.tag_configure("oversized", foreground=C["warn"])
        tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=sb.set)

        pending_state = {"res": {"items": [], "total_pending": 0, "total_bytes": 0, "oversized_tg": 0, "truncated": False}, "by_iid": {}, "filtered": []}

        def _populate():
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            tree.delete(*tree.get_children())
            pending_state["by_iid"].clear()
            items = pending_state["res"].get("items", [])
            filtered = filter_pending_files(items, query=search_var.get(), dest_filter=dest_var.get())
            pending_state["filtered"] = filtered
            for idx, rec in enumerate(filtered):
                iid = f"p_{idx}"
                pending_state["by_iid"][iid] = rec
                zebra = "odd" if (idx % 2) else "even"
                tags = (zebra, "oversized") if rec.get("oversized_tg") else (zebra,)
                tree.insert(
                    "",
                    "end",
                    iid=iid,
                    values=(rec["name"], format_bytes(rec["size"]), rec["category"], rec["dest_label"], rec["folder"]),
                    tags=tags,
                )
            shown_bytes = sum(int(r.get("size", 0) or 0) for r in filtered)
            summary_var.set(f"Shown: {len(filtered):,} ({format_bytes(shown_bytes)})")

        def _load_async():
            try:
                if dlg.winfo_exists():
                    status_lbl.configure(text="⏳  Scanning folders for pending files…", fg=C["accent"])
            except tk.TclError:
                return
            file_filter = self._build_file_filter()
            recursive = self.v_sub.get()
            tg_enabled = self.v_telegram_enabled.get()
            drive_enabled = self.v_drive_enabled.get()
            if self.uploader and hasattr(self.uploader, "history"):
                with self.uploader.history._lock:
                    tg_hist = set(self.uploader.history._items)
            else:
                tg_hist = load_hist(HISTORY_FILE) if tg_enabled else set()
            if self.drive_uploader:
                with self.drive_uploader._history_lock:
                    gd_hist = set(self.drive_uploader.uploaded)
            else:
                try:
                    from drive_backup import DRIVE_HISTORY_FILE, _load_history
                    gd_hist = _load_history(DRIVE_HISTORY_FILE) if drive_enabled else set()
                except Exception:
                    gd_hist = set()

            split_enabled = bool(self.v_split_large_files.get())
            folder_ignores = dict(self.folder_ignore_patterns)

            def _worker():
                tg_paths, gd_paths = extract_history_paths(tg_hist, gd_hist)
                res = collect_pending_files(
                    target_folders,
                    file_filter,
                    recursive=recursive,
                    tg_paths=tg_paths,
                    gd_paths=gd_paths,
                    tg_enabled=tg_enabled,
                    drive_enabled=drive_enabled,
                    limit=1000,
                    stop_event=stop_ev,
                    folder_destinations=dict(self.folder_destinations),
                    split_large_files=split_enabled,
                    folder_ignore_patterns=folder_ignores,
                )

                def _apply():
                    try:
                        if not dlg.winfo_exists():
                            return
                    except tk.TclError:
                        return
                    pending_state["res"] = res
                    trunc_note = " (showing first 1,000)" if res.get("truncated") else ""
                    if res["total_pending"] == 0:
                        status_lbl.configure(text="✅  Everything eligible in these folders is already backed up.", fg=C["done"])
                    else:
                        status_lbl.configure(
                            text=f"📦  {res['total_pending']:,} pending file(s) • {format_bytes(res['total_bytes'])}{trunc_note}",
                            fg=C["text"],
                        )
                    _populate()

                if not stop_ev.is_set():
                    self._post_ui(_apply)

            threading.Thread(target=_worker, daemon=True).start()

        def _enqueue_records(recs: list[dict]):
            if not recs:
                messagebox.showinfo("No files", "No pending files selected to queue.", parent=dlg)
                return
            if not self.running:
                self._start_backup()
                if not self.running:
                    messagebox.showwarning("Not configured", "Please configure at least one active destination before queueing uploads.", parent=dlg)
                    return
            queued_ops = 0
            for rec in recs:
                fpath = rec.get("path", "")
                if not fpath or not os.path.isfile(fpath):
                    continue
                self.cancelled_paths.discard(fpath)
                sent = False
                if rec.get("missing_tg") and self.uploader:
                    self.uploader.enqueue(fpath)
                    queued_ops += 1
                    sent = True
                if rec.get("missing_gd") and self.drive_uploader:
                    self.drive_uploader.enqueue(fpath)
                    queued_ops += 1
                    sent = True
                if not sent:
                    for sink in self.sinks:
                        sink.enqueue(fpath)
                        queued_ops += 1
            if queued_ops:
                self._log(f"📤  Pending Explorer queued {len(recs):,} file(s) ({queued_ops:,} transfer(s)).", "accent")
                self._show_toast(f"Queued {len(recs):,} pending file(s)", "done")

        def _queue_selected():
            sel = tree.selection()
            recs = [pending_state["by_iid"][i] for i in sel if i in pending_state["by_iid"]]
            _enqueue_records(recs)

        def _queue_all_shown():
            recs = list(pending_state.get("filtered") or ())
            _enqueue_records(recs)

        def _ignore_selected_ext():
            sel = tree.selection()
            if not sel or sel[0] not in pending_state["by_iid"]:
                messagebox.showinfo("No selection", "Select a pending file to add its extension or name to ignore patterns.", parent=dlg)
                return
            rec = pending_state["by_iid"][sel[0]]
            ext = Path(rec["name"]).suffix.lower()
            pat = f"*{ext}" if ext else rec["name"]
            merged = merge_ignore_patterns(self.v_ignore_patterns.get(), [pat])
            self.v_ignore_patterns.set(", ".join(merged))
            self._save()
            self._update_filter_test()
            self._update_fc_async()
            self._log(f"🛡️  Added ignore pattern '{pat}' from Pending Explorer.", "warn")
            self._show_toast(f"Ignored pattern {pat}", "warn")
            _load_async()

        def _open_sel_folder():
            sel = tree.selection()
            if not sel or sel[0] not in pending_state["by_iid"]:
                return
            folder = pending_state["by_iid"][sel[0]]["folder"]
            if not open_in_explorer(folder):
                messagebox.showwarning("Folder not found", f"Could not open:\n{folder}", parent=dlg)

        search_var.trace_add("write", lambda *_: _populate())
        dest_var.trace_add("write", lambda *_: _populate())
        tree.bind("<Double-1>", lambda _e: _open_sel_folder())

        btn_row = tk.Frame(dlg, bg=C["bg"])
        btn_row.pack(fill="x", padx=20, pady=(0, 16))
        self._big_btn(btn_row, "📤  Queue Selected", _queue_selected, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=14, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 8))
        self._big_btn(btn_row, "📤  Queue All Shown", _queue_all_shown, bg=C["accent2"], fg="white", hover=C["accent2_hover"], padx=12, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 8))
        self._big_btn(btn_row, "🚫  Ignore Pattern", _ignore_selected_ext, bg=C["tag"], fg=C["warn"], padx=12, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 8))
        self._big_btn(btn_row, "📂  Open Folder", _open_sel_folder, bg=C["tag"], fg=C["text"], padx=12, pady=8, font=("Segoe UI", 9)).pack(side="left", padx=(0, 8))
        self._big_btn(btn_row, "🔄  Refresh", _load_async, bg=C["tag"], fg=C["text"], padx=12, pady=8, font=("Segoe UI", 9)).pack(side="left")
        self._big_btn(btn_row, "Close", lambda: (stop_ev.set(), dlg.destroy()), bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9)).pack(side="right")

        dlg._pending_state = pending_state
        dlg._pending_tree = tree
        dlg._pending_search_var = search_var
        dlg._pending_dest_var = dest_var
        dlg._pending_populate = _populate
        self._last_pending_dlg = dlg
        _load_async()

    def _open_health_diagnostics(self, live_probe: bool = True):
        """Run off-thread readiness & health diagnostics and surface actionable fixes."""
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("System Health & Readiness Diagnostics")
        dlg.geometry("740x540")
        dlg.minsize(600, 440)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)
        stop_ev = threading.Event()
        dlg.protocol("WM_DELETE_WINDOW", lambda: (stop_ev.set(), dlg.destroy()))

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 10))
        hdr.grid_columnconfigure(0, weight=1)
        tk.Label(hdr, text="🩺  System Health & Readiness", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).grid(row=0, column=0, sticky="w")
        status_lbl = tk.Label(hdr, text="⏳  Running pre-flight checks off main thread…", font=("Segoe UI", 9), bg=C["bg"], fg=C["accent"])
        status_lbl.grid(row=1, column=0, sticky="w", pady=(2, 0))
        score_pill = tk.Label(
            hdr,
            text="…",
            font=("Consolas", 10, "bold"),
            bg=C["tag"],
            fg=C["text"],
            padx=12,
            pady=6,
            highlightbackground=C["border"],
            highlightthickness=1,
        )
        score_pill.grid(row=0, column=1, rowspan=2, sticky="e")

        body_sf = ScrollableFrame(dlg, bg=C["bg"])
        body_sf.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        checks_frame = body_sf.inner

        diag_state = {"report": None}

        def _run_action(action: str):
            if action == "open_folders":
                dlg.destroy()
                self._switch_tab("folders")
            elif action == "open_destinations":
                dlg.destroy()
                self._switch_tab("destinations")
            elif action == "open_settings":
                dlg.destroy()
                self._switch_tab("settings")
            elif action == "open_activity":
                dlg.destroy()
                self._switch_tab("activity")
            elif action == "open_history":
                dlg.destroy()
                self._open_history_inspector()
            elif action == "retry_failed":
                self._retry_all_failed()
                _run_async()
            elif action == "start_backup":
                self._start_backup()
                _run_async()
            elif action == "resume_or_override":
                if self._quiet_paused:
                    self._override_quiet_hours()
                elif self.paused:
                    self._pause_resume()
                _run_async()
            elif action == "override_quota":
                self._override_daily_quota()
                _run_async()
            elif action == "override_power":
                self._override_power_guard()
                _run_async()
            elif action == "cancel_snooze":
                self._cancel_snooze()
                _run_async()

        def _render_report(report: dict):
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            diag_state["report"] = report
            dlg._diag_report = report
            overall = report.get("overall", "Healthy")
            score = report.get("score", 100)
            ov_clr = C["done"] if overall == "Healthy" else (C["err"] if overall == "Offline" else C["warn"])
            status_lbl.configure(
                text=f"{report.get('passed', 0)} passed  •  {report.get('warnings', 0)} warning(s)  •  {report.get('errors', 0)} error(s)",
                fg=ov_clr,
            )
            score_pill.configure(text=f"● {overall} ({score}%)", fg=ov_clr, highlightbackground=ov_clr)
            self.v_health.set(overall)
            self._refresh_status_colors()

            for w in checks_frame.winfo_children():
                w.destroy()

            action_labels = {
                "open_folders": "Open Sources",
                "open_destinations": "Destinations",
                "open_settings": "Open Settings",
                "open_activity": "Open Queue",
                "open_history": "Inspect History",
                "retry_failed": "Retry Failed",
                "start_backup": "Start Backup",
                "resume_or_override": "Resume Now",
                "override_quota": "Override Today",
                "override_power": "Run on Battery Today",
                "cancel_snooze": "Resume Now",
            }
            for idx, chk in enumerate(report.get("checks", [])):
                st = chk.get("status", "ok")
                st_clr = C["done"] if st == "ok" else (C["err"] if st == "err" else C["warn"])
                st_ico = "✅" if st == "ok" else ("❌" if st == "err" else "⚠️")
                card = tk.Frame(checks_frame, bg=C["card"], highlightbackground=st_clr if st != "ok" else C["border"], highlightthickness=1)
                card.grid(row=idx, column=0, sticky="ew", pady=4)
                card.grid_columnconfigure(1, weight=1)
                tk.Frame(card, bg=st_clr, width=4).grid(row=0, column=0, sticky="ns")
                info = tk.Frame(card, bg=C["card"])
                info.grid(row=0, column=1, sticky="ew", padx=12, pady=10)
                tk.Label(info, text=f"{st_ico}  {chk.get('title', '')}", font=("Segoe UI", 10, "bold"), bg=C["card"], fg=C["text"], anchor="w").pack(anchor="w")
                tk.Label(info, text=chk.get("detail", ""), font=("Segoe UI", 9), bg=C["card"], fg=C["sub"], anchor="w", wraplength=500, justify="left").pack(anchor="w", pady=(2, 0))
                act = chk.get("action", "")
                if act and act in action_labels:
                    self._big_btn(
                        card,
                        action_labels[act],
                        lambda a=act: _run_action(a),
                        bg=C["tag"],
                        fg=st_clr,
                        padx=10,
                        pady=5,
                        font=("Segoe UI", 8, "bold"),
                    ).grid(row=0, column=2, padx=12, pady=10)

        def _run_async():
            try:
                if dlg.winfo_exists():
                    status_lbl.configure(text="⏳  Running pre-flight checks off main thread…", fg=C["accent"])
            except tk.TclError:
                return
            folders = list(self.watch_folders)
            paused_folders = set(self.paused_folders)
            tg_enabled = self.v_telegram_enabled.get()
            tok = self.v_token.get().strip()
            chat = self.v_chat.get().strip()
            tg_configured = bool(tok and chat)
            drive_enabled = self.v_drive_enabled.get()
            drive_creds = self.v_drive_credentials.get().strip()
            drive_configured = bool(drive_creds)
            drive_pkg_ok = drive_available()
            running = self.running
            paused = self.paused
            quiet_paused = self._quiet_paused
            pause_offline = self.v_pause_offline.get()
            q_sum = summarize_queue_items(self.queue_items)
            q_warn = safe_int(self.v_queue_warning.get(), 2500, 1)

            def _worker():
                net_ok = network_available() if (live_probe or pause_offline) else None
                tg_live_ok = None
                tg_live_note = ""
                if live_probe and tg_enabled and tg_configured and net_ok:
                    loop = asyncio.new_event_loop()
                    try:
                        async def _probe_tg():
                            async with Bot(token=tok) as bot:
                                info = await bot.get_me()
                                return f"@{info.username}"
                        tg_live_note = loop.run_until_complete(_probe_tg())
                        tg_live_ok = True
                    except Exception as exc:
                        tg_live_ok = False
                        tg_live_note = str(exc)[:80]
                    finally:
                        loop.close()

                drive_live_ok = None
                drive_live_note = ""
                if live_probe and drive_enabled and drive_configured and drive_pkg_ok and net_ok:
                    try:
                        from drive_backup import DRIVE_TOKEN_FILE
                        if self.drive_client and self.drive_client.service:
                            self.drive_client.test_connection()
                            drive_live_ok = True
                            drive_live_note = "token active"
                        elif os.path.isfile(DRIVE_TOKEN_FILE):
                            drive_live_ok = True
                            drive_live_note = "OAuth token cached"
                        else:
                            drive_live_ok = None
                    except Exception as exc:
                        drive_live_ok = False
                        drive_live_note = str(exc)[:80]

                try:
                    from drive_backup import DRIVE_HISTORY_FILE
                    gd_path = DRIVE_HISTORY_FILE
                except Exception:
                    gd_path = None
                try:
                    recs = annotate_history_existence(load_history_records(HISTORY_FILE, gd_path))
                    missing_hist_cnt = sum(1 for r in recs if not r.get("exists", True))
                except Exception:
                    missing_hist_cnt = 0

                report = evaluate_backup_readiness(
                    watch_folders=folders,
                    paused_folders=paused_folders,
                    tg_enabled=tg_enabled,
                    tg_configured=tg_configured,
                    drive_enabled=drive_enabled,
                    drive_configured=drive_configured,
                    drive_pkg_ok=drive_pkg_ok,
                    running=running,
                    paused=paused,
                    quiet_paused=quiet_paused,
                    network_ok=net_ok,
                    queue_pending=q_sum["pending"],
                    queue_errors=q_sum["errors"],
                    queue_warning=q_warn,
                    tg_live_ok=tg_live_ok,
                    tg_live_note=tg_live_note,
                    drive_live_ok=drive_live_ok,
                    drive_live_note=drive_live_note,
                    missing_history_count=missing_hist_cnt,
                    writable_paths=[CONFIG_FILE, HISTORY_FILE, STATS_FILE],
                    daily_quota_mb=self._current_quota_mb(),
                    today_bytes=int(self.stats.snapshot().get("data", {}).get("today", {}).get("bytes", 0) or 0),
                    quota_overridden_date=self._quota_override_date,
                    snooze_until=self._snooze_until,
                    auto_retry_failed_minutes=parse_auto_retry_minutes(self.v_auto_retry_label.get()),
                    eco_mode_enabled=bool(self.v_eco_mode.get()),
                    eco_state=str(self._eco_state or "real_time"),
                    eco_wake_minutes=parse_eco_wake_minutes(self.v_eco_wake_label.get()),
                    eco_active_limit_minutes=parse_eco_active_minutes(self.v_eco_active_label.get()),
                    power_guard_mode=parse_power_guard_mode(self.v_power_guard_label.get()),
                    power_status=self._last_power_status,
                    power_overridden_date=self._power_override_date,
                    min_free_disk_mb=parse_min_free_disk_mb(self.v_min_free_disk_label.get()),
                    disk_free_mb=get_disk_free_mb(self._archive_staging_dir),
                )
                if not stop_ev.is_set():
                    self._post_ui(_render_report, report)

            threading.Thread(target=_worker, daemon=True).start()

        def _copy_report():
            rep = diag_state.get("report")
            if not rep:
                return
            txt = format_diagnostics_report(rep)
            self.clipboard_clear()
            self.clipboard_append(txt)
            self.update_idletasks()
            self._show_toast("Diagnostic report copied to clipboard", "done")

        btn_row = tk.Frame(dlg, bg=C["bg"])
        btn_row.pack(fill="x", padx=20, pady=(0, 16))
        self._big_btn(btn_row, "🔄  Re-run Checks", _run_async, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=14, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 8))
        self._big_btn(btn_row, "📋  Copy Report", _copy_report, bg=C["tag"], fg=C["text"], padx=12, pady=8, font=("Segoe UI", 9)).pack(side="left")
        self._big_btn(btn_row, "Close", lambda: (stop_ev.set(), dlg.destroy()), bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9)).pack(side="right")

        dlg._diag_report = None
        dlg._diag_render = _render_report
        self._last_diag_dlg = dlg
        _run_async()

    def _open_duplicate_finder(self, folders: list[str] | None = None):
        """Scan watched folders off-thread for identical files and surface safe ignore/CSV tools."""
        target_folders = list(folders) if folders is not None else list(self.watch_folders)
        if not target_folders:
            messagebox.showinfo("No folders", "Add at least one folder in Backup Sources first.")
            return
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("Duplicate Files & Wasted-Space Finder")
        dlg.geometry("900x580")
        dlg.minsize(700, 440)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)
        stop_ev = threading.Event()
        dlg.protocol("WM_DELETE_WINDOW", lambda: (stop_ev.set(), dlg.destroy()))

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 8))
        hdr.grid_columnconfigure(0, weight=1)
        tk.Label(hdr, text="🧬  Duplicate Files & Storage Analyzer", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).grid(row=0, column=0, sticky="w")
        status_lbl = tk.Label(hdr, text="⏳  Scanning folders by size and MD5 off main thread…", font=("Segoe UI", 9), bg=C["bg"], fg=C["accent"])
        status_lbl.grid(row=1, column=0, sticky="w", pady=(2, 0))
        summary_pill = tk.Label(
            hdr,
            text="Scanning…",
            font=("Consolas", 9, "bold"),
            bg=C["tag"],
            fg=C["purple"],
            padx=12,
            pady=6,
            highlightbackground=C["border"],
            highlightthickness=1,
        )
        summary_pill.grid(row=0, column=1, rowspan=2, sticky="e")

        bar = tk.Frame(dlg, bg=C["bg"])
        bar.pack(fill="x", padx=20, pady=(4, 8))
        search_var = tk.StringVar()
        tk.Label(bar, text="Filter:", font=("Segoe UI", 9, "bold"), bg=C["bg"], fg=C["sub"]).pack(side="left", padx=(0, 6))
        s_box, _s_entry = self._make_search_box(bar, search_var, width=28)
        s_box.pack(side="left", padx=(0, 10))
        tk.Label(bar, text="Read-only scan — source files are never deleted", font=("Segoe UI", 8), bg=C["bg"], fg=C["sub"]).pack(side="right")

        tree_frame = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        tree_frame.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)
        cols = ("name", "size", "wasted", "backed", "folder")
        tree = ttk.Treeview(tree_frame, columns=cols, show="tree headings", selectmode="extended")
        tree.heading("#0", text="Group")
        tree.column("#0", width=92, anchor="w", stretch=False)
        for c_id, heading, w in [
            ("name", "File", 200),
            ("size", "File Size", 88),
            ("wasted", "Reclaimable", 96),
            ("backed", "Backed Up", 110),
            ("folder", "Folder", 270),
        ]:
            tree.heading(c_id, text=heading)
            tree.column(c_id, width=w, anchor="w")
        tree.tag_configure("group", background=C["card2"], foreground=C["accent"], font=("Segoe UI", 9, "bold"))
        tree.tag_configure("even", background=C["bg"], foreground=C["text"])
        tree.tag_configure("odd", background=C["odd_row"], foreground=C["text"])
        tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=sb.set)

        dup_state = {"report": None, "by_iid": {}}

        def _populate():
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            for iid in tree.get_children():
                tree.delete(iid)
            dup_state["by_iid"].clear()
            rep = dup_state.get("report")
            if not rep:
                return
            q = search_var.get().strip().lower()
            shown_groups = 0
            for g_idx, grp in enumerate(rep.get("groups", []), start=1):
                paths = grp.get("paths", [])
                if q:
                    matched = [
                        e for e in paths
                        if q in f"{e.get('name', '')} {e.get('folder', '')} {e.get('path', '')}".lower()
                    ]
                    if not matched:
                        continue
                else:
                    matched = paths
                shown_groups += 1
                sz_txt = format_bytes(grp.get("size", 0))
                wasted_txt = format_bytes(grp.get("wasted_bytes", 0))
                sample_name = paths[0].get("name", "") if paths else ""
                g_iid = f"grp_{g_idx}"
                tree.insert(
                    "",
                    "end",
                    iid=g_iid,
                    text=f"#{g_idx} ({grp.get('count', 0)}x)",
                    values=(sample_name, sz_txt, wasted_txt, f"MD5 {str(grp.get('hash', ''))[:8]}", f"{len(paths)} copies"),
                    tags=("group",),
                    open=True,
                )
                for p_idx, entry in enumerate(matched):
                    c_iid = f"{g_iid}_{p_idx}"
                    badges = []
                    if entry.get("in_tg"):
                        badges.append("TG")
                    if entry.get("in_gd"):
                        badges.append("Drive")
                    backed_txt = " + ".join(badges) if badges else "Not yet"
                    tree.insert(
                        g_iid,
                        "end",
                        iid=c_iid,
                        text="Copy",
                        values=(entry.get("name", ""), sz_txt, "—", backed_txt, entry.get("folder", "")),
                        tags=("even" if p_idx % 2 == 0 else "odd",),
                    )
                    dup_state["by_iid"][c_iid] = entry

            tg_n = rep.get("total_groups", 0)
            td_n = rep.get("total_duplicate_files", 0)
            tw_txt = format_bytes(rep.get("total_wasted_bytes", 0))
            sc_n = rep.get("scanned_files", 0)
            summary_pill.configure(text=f"{tg_n:,} groups • {tw_txt} extra")
            if tg_n == 0:
                status_lbl.configure(text=f"✅  No duplicate files found across {sc_n:,} scanned eligible file(s).", fg=C["done"])
            else:
                trunc = " (showing top 250 groups)" if rep.get("truncated") else ""
                status_lbl.configure(
                    text=f"Found {tg_n:,} duplicate group(s) ({td_n:,} extra copies, {tw_txt}) in {sc_n:,} files{trunc}.",
                    fg=C["warn"],
                )

        def _render_report(rep: dict):
            dup_state["report"] = rep
            _populate()

        def _run_scan():
            status_lbl.configure(text="⏳  Scanning folders by size and MD5 off main thread…", fg=C["accent"])
            file_filter = self._build_file_filter()
            recursive = self.v_sub.get()
            snap_tg = set(self.uploader.history._items) if (self.uploader and hasattr(self.uploader, "history")) else load_hist(HISTORY_FILE)
            try:
                from drive_backup import DRIVE_HISTORY_FILE
                snap_gd = set(self.drive_uploader.uploaded) if self.drive_uploader else load_hist(DRIVE_HISTORY_FILE)
            except Exception:
                snap_gd = set()

            folder_ignores = dict(self.folder_ignore_patterns)

            def _worker():
                tg_paths, gd_paths = extract_history_paths(snap_tg, snap_gd)
                rep = scan_duplicate_files(
                    target_folders,
                    file_filter=file_filter,
                    recursive=recursive,
                    stop_event=stop_ev,
                    max_groups=250,
                    tg_paths=tg_paths,
                    gd_paths=gd_paths,
                    folder_ignore_patterns=folder_ignores,
                )
                if not stop_ev.is_set() and not rep.get("cancelled"):
                    self._post_ui(_render_report, rep)

            threading.Thread(target=_worker, daemon=True).start()

        def _selected_entries() -> list[dict]:
            return [dup_state["by_iid"][iid] for iid in tree.selection() if iid in dup_state["by_iid"]]

        def _open_sel_folder():
            sel = _selected_entries()
            if sel:
                open_in_explorer(sel[0]["folder"])

        def _ignore_sel_patterns():
            sel = _selected_entries()
            if not sel:
                messagebox.showinfo("No copy selected", "Select one or more duplicate file copy rows to add to Ignore Patterns.", parent=dlg)
                return
            pats = []
            for item in sel:
                folder_name = os.path.basename(item.get("folder", ""))
                fname = item.get("name", "")
                if folder_name and fname:
                    pats.append(f"{folder_name}/{fname}")
                elif fname:
                    pats.append(fname)
            merged = merge_ignore_patterns(self.v_ignore_patterns.get(), pats)
            self.v_ignore_patterns.set(", ".join(merged))
            self._save()
            self._log(f"🛡️  Added {len(pats)} duplicate ignore pattern(s).", "accent2")
            self._show_toast(f"Added {len(pats)} ignore pattern(s)", "done")
            _run_scan()

        def _export_csv():
            rep = dup_state.get("report")
            if not rep or not rep.get("groups"):
                messagebox.showinfo("No duplicates", "No duplicate groups to export.", parent=dlg)
                return
            out_path = filedialog.asksaveasfilename(
                parent=dlg,
                title="Export Duplicate Files CSV",
                defaultextension=".csv",
                initialfile=f"telegrambackup_duplicates_{date.today().isoformat()}.csv",
                filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            )
            if not out_path:
                return
            try:
                rows = export_duplicates_csv(rep, out_path)
                self._show_toast(f"Exported {rows:,} duplicate rows", "done")
            except OSError as exc:
                messagebox.showerror("Export failed", str(exc), parent=dlg)

        search_var.trace_add("write", lambda *_: _populate())
        tree.bind("<Double-1>", lambda _e: _open_sel_folder())

        btn_row = tk.Frame(dlg, bg=C["bg"])
        btn_row.pack(fill="x", padx=20, pady=(0, 16))
        self._big_btn(btn_row, "📂  Open Folder", _open_sel_folder, bg=C["tag"], fg=C["text"], padx=12, pady=8, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "🛡️  Ignore Selected", _ignore_sel_patterns, bg=C["tag"], fg=C["warn"], padx=12, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "📊  Export CSV", _export_csv, bg=C["accent2"], fg="white", hover=C["accent2_hover"], padx=12, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "🔄  Rescan", _run_scan, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=12, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left")
        self._big_btn(btn_row, "Close", lambda: (stop_ev.set(), dlg.destroy()), bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9)).pack(side="right")

        dlg._dup_state = dup_state
        dlg._dup_tree = tree
        dlg._dup_search_var = search_var
        dlg._dup_render = _render_report
        self._last_dup_dlg = dlg
        _run_scan()

    def _open_storage_analyzer(self, folders: list[str] | None = None):
        """Inspect local storage footprint by category, folder, and top largest files off-thread."""
        target_folders = list(folders) if folders is not None else list(self.watch_folders)
        if not target_folders:
            messagebox.showinfo("No folders", "Add at least one folder in Backup Sources first.")
            return
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("Storage Footprint & Large-File Analyzer")
        dlg.geometry("920x620")
        dlg.minsize(720, 460)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)
        stop_ev = threading.Event()
        dlg.protocol("WM_DELETE_WINDOW", lambda: (stop_ev.set(), dlg.destroy()))

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 8))
        hdr.grid_columnconfigure(0, weight=1)
        tk.Label(hdr, text="📊  Storage Footprint & Large-File Analyzer", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).grid(row=0, column=0, sticky="w")
        status_lbl = tk.Label(hdr, text="⏳  Analyzing watched folders off main thread…", font=("Segoe UI", 9), bg=C["bg"], fg=C["accent"])
        status_lbl.grid(row=1, column=0, sticky="w", pady=(2, 0))

        cards_row = tk.Frame(dlg, bg=C["bg"])
        cards_row.pack(fill="x", padx=20, pady=(4, 10))
        cards_row.grid_columnconfigure((0, 1, 2, 3), weight=1)
        metric_vars = {
            "total": tk.StringVar(value="…"),
            "eligible": tk.StringVar(value="…"),
            "oversized": tk.StringVar(value="…"),
            "filtered": tk.StringVar(value="…"),
        }
        for col, (k, title, clr) in enumerate([
            ("total", "TOTAL FOOTPRINT", C["accent2"]),
            ("eligible", "ELIGIBLE BACKUP", C["done"]),
            ("oversized", ">50 MB (DRIVE ONLY)", C["warn"]),
            ("filtered", "FILTERED / IGNORED", C["sub"]),
        ]):
            card = tk.Frame(cards_row, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            card.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 4, 0))
            tk.Frame(card, bg=clr, height=3).pack(fill="x")
            tk.Label(card, textvariable=metric_vars[k], font=("Consolas", 13, "bold"), bg=C["card"], fg=clr).pack(pady=(8, 2))
            tk.Label(card, text=title, font=("Segoe UI", 7, "bold"), bg=C["card"], fg=C["sub"]).pack(pady=(0, 8))

        cat_card = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        cat_card.pack(fill="x", padx=20, pady=(0, 10))
        cat_card.grid_columnconfigure(0, weight=1)
        tk.Label(cat_card, text="STORAGE BY CATEGORY", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent"]).pack(anchor="w", padx=14, pady=(10, 4))
        cat_rows_frame = tk.Frame(cat_card, bg=C["card"])
        cat_rows_frame.pack(fill="x", padx=14, pady=(0, 10))

        bar = tk.Frame(dlg, bg=C["bg"])
        bar.pack(fill="x", padx=20, pady=(0, 6))
        search_var = tk.StringVar()
        oversized_only = tk.BooleanVar(value=False)
        tk.Label(bar, text="Largest Files:", font=("Segoe UI", 9, "bold"), bg=C["bg"], fg=C["text"]).pack(side="left", padx=(0, 8))
        s_box, _s_entry = self._make_search_box(bar, search_var, width=26)
        s_box.pack(side="left", padx=(0, 10))
        tk.Checkbutton(
            bar,
            text="  >50 MB only",
            variable=oversized_only,
            command=lambda: _populate_tree(),
            bg=C["bg"],
            fg=C["text"],
            activebackground=C["bg"],
            activeforeground=C["text"],
            selectcolor=C["tag"],
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left")
        shown_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=shown_var, font=("Consolas", 8, "bold"), bg=C["bg"], fg=C["sub"]).pack(side="right")

        tree_frame = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        tree_frame.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)
        cols = ("name", "category", "size", "tg", "folder")
        tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="extended")
        for c_id, heading, w in [
            ("name", "File", 210),
            ("category", "Category", 120),
            ("size", "Size", 95),
            ("tg", "Telegram Limit", 125),
            ("folder", "Folder", 290),
        ]:
            tree.heading(c_id, text=heading)
            tree.column(c_id, width=w, anchor="w")
        tree.tag_configure("even", background=C["bg"], foreground=C["text"])
        tree.tag_configure("odd", background=C["odd_row"], foreground=C["text"])
        tree.tag_configure("oversized", foreground=C["warn"])
        tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=sb.set)

        st_state = {"report": None, "by_iid": {}}

        def _populate_tree():
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            tree.delete(*tree.get_children())
            st_state["by_iid"].clear()
            rep = st_state.get("report")
            if not rep:
                return
            q = search_var.get().strip().lower()
            only_big = bool(oversized_only.get())
            shown = 0
            for idx, item in enumerate(rep.get("largest_files", [])):
                if only_big and not item.get("oversized_tg"):
                    continue
                if q:
                    hay = f"{item.get('name', '')} {item.get('category', '')} {item.get('folder', '')}".lower()
                    if q not in hay:
                        continue
                iid = f"sf_{idx}"
                st_state["by_iid"][iid] = item
                zebra = "odd" if (shown % 2) else "even"
                tags = (zebra, "oversized") if item.get("oversized_tg") else (zebra,)
                tg_txt = "⚠ >50 MB (Drive)" if item.get("oversized_tg") else "✓ Telegram + Drive"
                tree.insert(
                    "",
                    "end",
                    iid=iid,
                    values=(item.get("name", ""), item.get("category", ""), format_bytes(item.get("size", 0)), tg_txt, item.get("folder", "")),
                    tags=tags,
                )
                shown += 1
            shown_var.set(f"Showing {shown:,} file(s)")

        def _render_report(rep: dict):
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            st_state["report"] = rep
            metric_vars["total"].set(format_bytes(rep.get("total_bytes", 0)))
            metric_vars["eligible"].set(f"{rep.get('eligible_files', 0):,} ({format_bytes(rep.get('eligible_bytes', 0))})")
            metric_vars["oversized"].set(f"{rep.get('oversized_tg_files', 0):,} ({format_bytes(rep.get('oversized_tg_bytes', 0))})")
            metric_vars["filtered"].set(f"{rep.get('filtered_files', 0):,} ({format_bytes(rep.get('filtered_bytes', 0))})")
            pruned_txt = f"  •  Pruned dirs: {rep.get('pruned_dirs', 0):,}" if rep.get("pruned_dirs") else ""
            status_lbl.configure(
                text=f"✅  Scanned {rep.get('total_files', 0):,} file(s) across {len(rep.get('by_folder', []))} folder(s){pruned_txt}",
                fg=C["done"],
            )
            for w in cat_rows_frame.winfo_children():
                w.destroy()
            cats = rep.get("by_category", [])
            if not cats:
                tk.Label(cat_rows_frame, text="No eligible files found in selected folders.", font=("Segoe UI", 9), bg=C["card"], fg=C["sub"]).pack(anchor="w")
            else:
                palette = [C["accent"], C["accent2"], C["purple"], C["done"], C["warn"]]
                grid_f = tk.Frame(cat_rows_frame, bg=C["card"])
                grid_f.pack(fill="x")
                grid_f.grid_columnconfigure((0, 1), weight=1)
                for c_idx, crow in enumerate(cats[:6]):
                    r_i, col_i = divmod(c_idx, 2)
                    cell = tk.Frame(grid_f, bg=C["card"])
                    cell.grid(row=r_i, column=col_i, sticky="ew", padx=(0 if col_i == 0 else 10, 10 if col_i == 0 else 0), pady=3)
                    cell.grid_columnconfigure(0, weight=1)
                    lbl_r = tk.Frame(cell, bg=C["card"])
                    lbl_r.grid(row=0, column=0, sticky="ew")
                    tk.Label(lbl_r, text=crow["category"], font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["text"]).pack(side="left")
                    tk.Label(
                        lbl_r,
                        text=f"{crow['files']:,} • {format_bytes(crow['bytes'])} ({crow['share'] * 100:.0f}%)",
                        font=("Consolas", 8),
                        bg=C["card"],
                        fg=C["sub"],
                    ).pack(side="right")
                    m = tk.Canvas(cell, bg=C["prog_bg"], height=6, bd=0, highlightthickness=0)
                    m.grid(row=1, column=0, sticky="ew", pady=(2, 2))
                    clr = palette[c_idx % len(palette)]
                    m.bind("<Configure>", lambda e, cv=m, sh=crow["share"], fc=clr, tc=C["prog_bg"]: draw_capsule_bar(cv, sh, tc, fc, width=e.width, height=e.height))
            _populate_tree()

        def _run_scan():
            try:
                if dlg.winfo_exists():
                    status_lbl.configure(text="⏳  Analyzing watched folders off main thread…", fg=C["accent"])
            except tk.TclError:
                return
            file_filter = self._build_file_filter()
            recursive = self.v_sub.get()
            folder_ignores = dict(self.folder_ignore_patterns)

            def _worker():
                rep = analyze_storage_footprint(
                    target_folders,
                    file_filter,
                    recursive=recursive,
                    stop_event=stop_ev,
                    top_n=50,
                    folder_ignore_patterns=folder_ignores,
                )
                if not stop_ev.is_set() and not rep.get("cancelled"):
                    self._post_ui(_render_report, rep)

            threading.Thread(target=_worker, daemon=True).start()

        def _selected_items() -> list[dict]:
            return [st_state["by_iid"][iid] for iid in tree.selection() if iid in st_state["by_iid"]]

        def _open_sel():
            sel = _selected_items()
            if sel:
                open_in_explorer(sel[0]["folder"])

        def _queue_sel():
            sel = _selected_items()
            if not sel:
                messagebox.showinfo("No file selected", "Select one or more files from the list to queue.", parent=dlg)
                return
            if not self.running:
                self._start_backup()
                if not self.running:
                    messagebox.showwarning("Not configured", "Configure an active destination first.", parent=dlg)
                    return
            queued = 0
            for item in sel:
                fp = item.get("path", "")
                if fp and os.path.isfile(fp):
                    self.cancelled_paths.discard(fp)
                    for sink in self._sinks_for_path(fp):
                        sink.enqueue(fp)
                    queued += 1
            if queued:
                self._show_toast(f"Queued {queued:,} file(s) from Storage Analyzer", "done")

        def _ignore_sel_ext():
            sel = _selected_items()
            if not sel:
                messagebox.showinfo("No file selected", "Select a file row to ignore its filename pattern.", parent=dlg)
                return
            pats = [it["name"] for it in sel if it.get("name")]
            merged = merge_ignore_patterns(self.v_ignore_patterns.get(), pats)
            self.v_ignore_patterns.set(", ".join(merged))
            self._save()
            self._show_toast(f"Added {len(pats)} ignore pattern(s)", "done")
            _run_scan()

        def _export_csv():
            rep = st_state.get("report")
            if not rep:
                return
            out_path = filedialog.asksaveasfilename(
                parent=dlg,
                title="Export Storage Footprint CSV",
                defaultextension=".csv",
                initialfile=f"telegrambackup_storage_{date.today().isoformat()}.csv",
                filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            )
            if not out_path:
                return
            try:
                rows = export_footprint_csv(rep, out_path)
                self._show_toast(f"Exported {rows:,} storage rows", "done")
            except OSError as exc:
                messagebox.showerror("Export failed", str(exc), parent=dlg)

        search_var.trace_add("write", lambda *_: _populate_tree())
        tree.bind("<Double-1>", lambda _e: _open_sel())

        btn_row = tk.Frame(dlg, bg=C["bg"])
        btn_row.pack(fill="x", padx=20, pady=(0, 16))
        self._big_btn(btn_row, "📂  Open Folder", _open_sel, bg=C["tag"], fg=C["text"], padx=11, pady=8, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "⚡  Queue Selected", _queue_sel, bg=C["tag"], fg=C["accent"], padx=11, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "🛡️  Ignore File Name", _ignore_sel_ext, bg=C["tag"], fg=C["warn"], padx=11, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "📊  Export CSV", _export_csv, bg=C["accent2"], fg="white", hover=C["accent2_hover"], padx=11, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "🔄  Rescan", _run_scan, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=11, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left")
        self._big_btn(btn_row, "Close", lambda: (stop_ev.set(), dlg.destroy()), bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9)).pack(side="right")

        dlg._storage_state = st_state
        dlg._storage_tree = tree
        dlg._storage_search_var = search_var
        dlg._storage_oversized_var = oversized_only
        dlg._storage_render = _render_report
        self._last_storage_dlg = dlg
        _run_scan()

    def _open_modified_detector(self, folders: list[str] | None = None):
        """Scan tracked files off-thread to detect edits since their last backup."""
        target_folders = list(folders) if folders is not None else list(self.watch_folders)
        if not target_folders:
            messagebox.showinfo("No folders", "Add at least one folder in Backup Sources first.")
            return
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("Modified Since Last Backup")
        dlg.geometry("900x560")
        dlg.minsize(700, 420)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)
        stop_ev = threading.Event()
        dlg.protocol("WM_DELETE_WINDOW", lambda: (stop_ev.set(), dlg.destroy()))

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 8))
        hdr.grid_columnconfigure(0, weight=1)
        tk.Label(hdr, text="🔄  Modified-Since-Backup Detector", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).grid(row=0, column=0, sticky="w")
        status_lbl = tk.Label(hdr, text="⏳  Comparing tracked files on disk against backup history…", font=("Segoe UI", 9), bg=C["bg"], fg=C["accent"])
        status_lbl.grid(row=1, column=0, sticky="w", pady=(2, 0))
        summary_pill = tk.Label(
            hdr,
            text="Scanning…",
            font=("Consolas", 9, "bold"),
            bg=C["tag"],
            fg=C["warn"],
            padx=12,
            pady=6,
            highlightbackground=C["border"],
            highlightthickness=1,
        )
        summary_pill.grid(row=0, column=1, rowspan=2, sticky="e")

        bar = tk.Frame(dlg, bg=C["bg"])
        bar.pack(fill="x", padx=20, pady=(4, 8))
        search_var = tk.StringVar()
        dest_var = tk.StringVar(value="All")
        tk.Label(bar, text="Search:", font=("Segoe UI", 9, "bold"), bg=C["bg"], fg=C["sub"]).pack(side="left", padx=(0, 6))
        s_box, _s_entry = self._make_search_box(bar, search_var, width=26)
        s_box.pack(side="left", padx=(0, 8))
        dest_om = tk.OptionMenu(bar, dest_var, "All", "Telegram", "Google Drive")
        self._style_option_menu(dest_om)
        dest_om.pack(side="left", padx=(0, 10))
        tk.Label(bar, text="Catches edited files even when Watch Modified is OFF", font=("Segoe UI", 8), bg=C["bg"], fg=C["sub"]).pack(side="right")

        tree_frame = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        tree_frame.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)
        cols = ("name", "size", "modified", "dest", "category", "folder")
        tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="extended")
        for c_id, heading, w in [
            ("name", "File", 190),
            ("size", "Size", 84),
            ("modified", "Last Modified", 122),
            ("dest", "Out of Sync", 104),
            ("category", "Category", 112),
            ("folder", "Folder", 230),
        ]:
            tree.heading(c_id, text=heading)
            tree.column(c_id, width=w, anchor="w")
        tree.tag_configure("even", background=C["bg"], foreground=C["text"])
        tree.tag_configure("odd", background=C["odd_row"], foreground=C["text"])
        tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=sb.set)

        mod_state = {"report": None, "filtered": [], "by_iid": {}}

        def _populate():
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            for iid in tree.get_children():
                tree.delete(iid)
            mod_state["by_iid"].clear()
            rep = mod_state.get("report")
            if not rep:
                mod_state["filtered"] = []
                return
            filtered = filter_modified_files(rep.get("items", []), search_var.get(), dest_var.get())
            mod_state["filtered"] = filtered
            for idx, item in enumerate(filtered):
                iid = f"mod_{idx}"
                tree.insert(
                    "",
                    "end",
                    iid=iid,
                    values=(
                        item.get("name", ""),
                        format_bytes(item.get("size", 0)),
                        item.get("modified_at", ""),
                        item.get("dest_label", ""),
                        item.get("category", ""),
                        item.get("folder", ""),
                    ),
                    tags=("even" if idx % 2 == 0 else "odd",),
                )
                mod_state["by_iid"][iid] = item

            tot_m = rep.get("total_modified", 0)
            tot_b = format_bytes(rep.get("total_bytes", 0))
            checked_n = rep.get("checked_tracked", 0)
            summary_pill.configure(text=f"{tot_m:,} modified • {tot_b}")
            if tot_m == 0:
                status_lbl.configure(
                    text=f"✅  All {checked_n:,} tracked eligible file(s) match their latest backup.",
                    fg=C["done"],
                )
            else:
                trunc = " (showing first 500)" if rep.get("truncated") else ""
                status_lbl.configure(
                    text=f"Found {tot_m:,} modified file(s) ({tot_b}) across {checked_n:,} tracked files{trunc} — showing {len(filtered):,}.",
                    fg=C["warn"],
                )

        def _render_report(rep: dict):
            mod_state["report"] = rep
            _populate()

        def _run_scan():
            status_lbl.configure(text="⏳  Comparing tracked files on disk against backup history…", fg=C["accent"])
            file_filter = self._build_file_filter()
            recursive = self.v_sub.get()
            tg_enabled = self.v_telegram_enabled.get()
            drive_enabled = self.v_drive_enabled.get()
            folder_dests = dict(self.folder_destinations)
            snap_tg = set(self.uploader.history._items) if (self.uploader and hasattr(self.uploader, "history")) else load_hist(HISTORY_FILE)
            try:
                from drive_backup import DRIVE_HISTORY_FILE
                snap_gd = set(self.drive_uploader.uploaded) if self.drive_uploader else load_hist(DRIVE_HISTORY_FILE)
            except Exception:
                snap_gd = set()

            split_enabled = bool(self.v_split_large_files.get())
            folder_ignores = dict(self.folder_ignore_patterns)

            def _worker():
                rep = detect_modified_files(
                    target_folders,
                    file_filter=file_filter,
                    recursive=recursive,
                    tg_history=snap_tg,
                    drive_history=snap_gd,
                    tg_enabled=tg_enabled,
                    drive_enabled=drive_enabled,
                    limit=500,
                    stop_event=stop_ev,
                    folder_destinations=folder_dests,
                    split_large_files=split_enabled,
                    folder_ignore_patterns=folder_ignores,
                )
                if not stop_ev.is_set() and not rep.get("cancelled"):
                    self._post_ui(_render_report, rep)

            threading.Thread(target=_worker, daemon=True).start()

        def _enqueue_records(recs: list[dict]):
            if not recs:
                messagebox.showinfo("Nothing to queue", "Select one or more modified files first.", parent=dlg)
                return
            if not self.running:
                messagebox.showinfo("Backup stopped", "Start backup first to queue modified files for re-upload.", parent=dlg)
                return
            queued_ops = 0
            for rec in recs:
                fpath = rec.get("path", "")
                if not fpath or not os.path.isfile(fpath):
                    continue
                self.cancelled_paths.discard(fpath)
                if rec.get("changed_tg") and self.uploader:
                    self.uploader.enqueue(fpath)
                    queued_ops += 1
                if rec.get("changed_gd") and self.drive_uploader:
                    self.drive_uploader.enqueue(fpath)
                    queued_ops += 1
            if queued_ops:
                self._log(f"🔄  Modified Detector queued {len(recs):,} edited file(s) ({queued_ops:,} transfer(s)).", "accent")
                self._show_toast(
                    f"Queued {len(recs):,} modified file(s)",
                    "done",
                    action_label="View Queue →",
                    action_cmd=lambda: self._switch_tab("activity"),
                )

        def _queue_sel():
            recs = [mod_state["by_iid"][i] for i in tree.selection() if i in mod_state["by_iid"]]
            _enqueue_records(recs)

        def _queue_all():
            _enqueue_records(list(mod_state.get("filtered") or ()))

        def _open_sel():
            sel = tree.selection()
            if sel and sel[0] in mod_state["by_iid"]:
                open_in_explorer(mod_state["by_iid"][sel[0]]["folder"])

        def _ignore_sel():
            sel = tree.selection()
            if not sel or sel[0] not in mod_state["by_iid"]:
                messagebox.showinfo("No selection", "Select a modified file to add an ignore pattern.", parent=dlg)
                return
            rec = mod_state["by_iid"][sel[0]]
            folder_name = os.path.basename(rec.get("folder", ""))
            pat = f"{folder_name}/{rec['name']}" if folder_name else rec["name"]
            merged = merge_ignore_patterns(self.v_ignore_patterns.get(), [pat])
            self.v_ignore_patterns.set(", ".join(merged))
            self._save()
            self._update_filter_test()
            self._show_toast(f"Added ignore pattern {pat}", "warn")
            _run_scan()

        def _export_csv():
            rep = mod_state.get("report")
            if not rep or not rep.get("items"):
                messagebox.showinfo("No modified files", "No modified files to export.", parent=dlg)
                return
            out_path = filedialog.asksaveasfilename(
                parent=dlg,
                title="Export Modified Files CSV",
                defaultextension=".csv",
                initialfile=f"telegrambackup_modified_{date.today().isoformat()}.csv",
                filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            )
            if not out_path:
                return
            try:
                rows = export_modified_csv(rep, out_path)
                self._show_toast(f"Exported {rows:,} modified file(s)", "done")
            except OSError as exc:
                messagebox.showerror("Export failed", str(exc), parent=dlg)

        search_var.trace_add("write", lambda *_: _populate())
        dest_var.trace_add("write", lambda *_: _populate())
        tree.bind("<Double-1>", lambda _e: _open_sel())

        btn_row = tk.Frame(dlg, bg=C["bg"])
        btn_row.pack(fill="x", padx=20, pady=(0, 16))
        self._big_btn(btn_row, "📤  Queue Selected", _queue_sel, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=12, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "📤  Queue All Shown", _queue_all, bg=C["accent2"], fg="white", hover=C["accent2_hover"], padx=12, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "🛡️  Ignore File", _ignore_sel, bg=C["tag"], fg=C["warn"], padx=10, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "📂  Open Folder", _open_sel, bg=C["tag"], fg=C["text"], padx=10, pady=8, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "📊  Export CSV", _export_csv, bg=C["tag"], fg=C["accent2"], padx=10, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 6))
        self._big_btn(btn_row, "🔄  Rescan", _run_scan, bg=C["tag"], fg=C["text"], padx=10, pady=8, font=("Segoe UI", 9)).pack(side="left")
        self._big_btn(btn_row, "Close", lambda: (stop_ev.set(), dlg.destroy()), bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9)).pack(side="right")

        dlg._mod_state = mod_state
        dlg._mod_tree = tree
        dlg._mod_search_var = search_var
        dlg._mod_dest_var = dest_var
        dlg._mod_render = _render_report
        self._last_modified_dlg = dlg
        _run_scan()

    def _open_backup_report(self):
        """Open the Persistent Recent Transfers & Backup Audit Report dialog (Ctrl+R)."""
        prev = getattr(self, "_last_report_dlg", None)
        if prev is not None:
            try:
                if prev.winfo_exists():
                    prev.destroy()
            except tk.TclError:
                pass
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("Backup Audit Report & Recent Transfers")
        dlg.geometry("920x610")
        dlg.minsize(780, 480)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)

        snap = self.stats.snapshot()
        q_sum = summarize_queue_items(self.queue_items)
        report = generate_backup_audit_report(
            snap,
            self.watch_folders,
            folder_coverage=self.folder_coverage,
            folder_destinations=self.folder_destinations,
            tg_enabled=self.v_telegram_enabled.get(),
            drive_enabled=self.v_drive_enabled.get(),
            queue_summary=q_sum,
            health=self.v_health.get(),
            version=VERSION,
            daily_quota_mb=self._current_quota_mb(),
        )

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 8))
        tk.Label(hdr, text="📄  Backup Audit Report & Recent Transfers", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).pack(side="left")
        tk.Label(hdr, text=f"Generated {report['generated_at']}  •  PC {report['machine_id']}", font=("Consolas", 8), bg=C["bg"], fg=C["sub"]).pack(side="right")

        kpi_row = tk.Frame(dlg, bg=C["bg"])
        kpi_row.pack(fill="x", padx=20, pady=(0, 10))
        kpi_row.grid_columnconfigure((0, 1, 2, 3), weight=1)
        s = report["summary"]
        for col, (k_lbl, k_val, k_clr) in enumerate([
            ("ALL-TIME UPLOADED", f"{s['all_time_uploaded']:,}", C["done"]),
            ("TOTAL DATA", format_bytes(s["all_time_bytes"]), C["accent"]),
            ("SUCCESS RATE", f"{s['success_rate_pct']:.1f}%", C["done"] if s["success_rate_pct"] >= 95 else C["warn"]),
            ("RECENT LOGGED", f"{len(report['recent_transfers']):,}", C["accent2"]),
        ]):
            card = tk.Frame(kpi_row, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            card.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 6, 0))
            tk.Label(card, text=k_val, font=("Consolas", 14, "bold"), bg=C["card"], fg=k_clr).pack(pady=(8, 2))
            tk.Label(card, text=k_lbl, font=("Segoe UI", 7, "bold"), bg=C["card"], fg=C["sub"]).pack(pady=(0, 8))

        fbar = tk.Frame(dlg, bg=C["bg"])
        fbar.pack(fill="x", padx=20, pady=(0, 8))
        tk.Label(fbar, text="Filter:", font=("Segoe UI", 9, "bold"), bg=C["bg"], fg=C["sub"]).pack(side="left", padx=(0, 6))
        search_var = tk.StringVar()
        s_box, _s_entry = self._make_search_box(fbar, search_var, width=28)
        s_box.pack(side="left", padx=(0, 8))
        dest_var = tk.StringVar(value="All")
        dest_menu = tk.OptionMenu(fbar, dest_var, "All", "Telegram", "Google Drive")
        self._style_option_menu(dest_menu)
        dest_menu.pack(side="left")
        shown_var = tk.StringVar(value="")
        tk.Label(fbar, textvariable=shown_var, font=("Consolas", 8), bg=C["bg"], fg=C["sub"]).pack(side="right")

        tf = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        tf.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        tf.grid_rowconfigure(0, weight=1)
        tf.grid_columnconfigure(0, weight=1)
        cols = ("time", "file", "size", "dest", "category", "path")
        tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="browse")
        for col, title, w in [
            ("time", "Timestamp", 136),
            ("file", "File", 190),
            ("size", "Size", 84),
            ("dest", "Destination", 104),
            ("category", "Category", 118),
            ("path", "Path", 230),
        ]:
            tree.heading(col, text=title)
            tree.column(col, width=w, anchor="w")
        tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tf, orient="vertical", command=tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=sb.set)
        tree.tag_configure("odd", background=C["odd_row"])
        tree.tag_configure("even", background=C["bg"])

        rec_state = {"items": list(report["recent_transfers"]), "visible": []}

        def _populate(*_a):
            try:
                if not tree.winfo_exists():
                    return
            except tk.TclError:
                return
            tree.delete(*tree.get_children())
            visible = filter_recent_transfers(rec_state["items"], search_var.get(), dest_var.get())
            rec_state["visible"] = visible
            shown_var.set(f"Showing {len(visible):,} / {len(rec_state['items']):,}")
            for idx, r in enumerate(visible):
                tag = "odd" if (idx % 2) else "even"
                tree.insert("", "end", iid=str(idx), values=(
                    r.get("timestamp", ""),
                    r.get("name", ""),
                    format_bytes(r.get("size", 0)),
                    r.get("destination", ""),
                    r.get("category", ""),
                    r.get("path", ""),
                ), tags=(tag,))

        def _open_sel():
            sel = tree.selection()
            if not sel:
                return
            idx = int(sel[0])
            if 0 <= idx < len(rec_state["visible"]):
                p = rec_state["visible"][idx].get("path", "")
                folder = str(Path(p).parent) if p else ""
                if not folder or not open_in_explorer(folder):
                    messagebox.showwarning("Folder not found", f"Could not open:\n{folder or p}", parent=dlg)

        def _export_report(kind: str):
            ext = ".html" if kind == "html" else ".md"
            ft = [("HTML Report", "*.html")] if kind == "html" else [("Markdown Report", "*.md")]
            out_path = filedialog.asksaveasfilename(
                parent=dlg,
                title=f"Export Backup Audit Report ({kind.upper()})",
                defaultextension=ext,
                initialfile=f"telegrambackup_report_{date.today().isoformat()}{ext}",
                filetypes=ft + [("All files", "*.*")],
            )
            if not out_path:
                return

            def _write_worker():
                try:
                    if kind == "html":
                        rows = export_backup_report_html(report, out_path)
                    else:
                        rows = export_backup_report_md(report, out_path)
                    self._post_ui(
                        lambda: (
                            self._log(f"📄  Exported {kind.upper()} audit report ({rows:,} transfers) to {os.path.basename(out_path)}", "done"),
                            self._show_toast(f"{kind.upper()} audit report exported", "done"),
                        )
                    )
                except OSError as exc:
                    self._post_ui(lambda e=str(exc): messagebox.showerror("Export failed", e, parent=dlg))

            threading.Thread(target=_write_worker, daemon=True).start()

        search_var.trace_add("write", _populate)
        dest_var.trace_add("write", _populate)
        tree.bind("<Double-1>", lambda _e: _open_sel())

        btn_row = tk.Frame(dlg, bg=C["bg"])
        btn_row.pack(fill="x", padx=20, pady=(0, 16))
        self._big_btn(btn_row, "🌐  Export HTML Report", lambda: _export_report("html"), bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=14, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 8))
        self._big_btn(btn_row, "📝  Export Markdown", lambda: _export_report("md"), bg=C["accent2"], fg="white", hover=C["accent2_hover"], padx=14, pady=8, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 8))
        self._big_btn(btn_row, "📂  Open Folder", _open_sel, bg=C["tag"], fg=C["text"], padx=12, pady=8, font=("Segoe UI", 9)).pack(side="left")
        self._big_btn(btn_row, "Close", dlg.destroy, bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9)).pack(side="right")

        dlg._report_data = report
        dlg._report_tree = tree
        dlg._report_search_var = search_var
        dlg._report_dest_var = dest_var
        dlg._report_populate = _populate
        self._last_report_dlg = dlg
        _populate()

    def _get_command_palette_entries(self) -> list[dict]:
        """Return structured actions for the Ctrl+K Quick Command Palette."""
        theme_target = "Light" if self.theme_name.get() == "dark" else "Dark"
        return [
            {"title": "Go to Dashboard", "category": "Navigation", "keywords": "home overview main", "shortcut": "Ctrl+1", "cmd": lambda: self._switch_tab("main")},
            {"title": "Go to Backup Sources", "category": "Navigation", "keywords": "folders watch coverage", "shortcut": "Ctrl+2", "cmd": lambda: self._switch_tab("folders")},
            {"title": "Go to Destinations", "category": "Navigation", "keywords": "telegram google drive", "shortcut": "Ctrl+3", "cmd": lambda: self._switch_tab("destinations")},
            {"title": "Go to File Filters", "category": "Navigation", "keywords": "ignore extensions size", "shortcut": "Ctrl+4", "cmd": lambda: self._switch_tab("filetypes")},
            {"title": "Go to Activity & Queue", "category": "Navigation", "keywords": "queue log progress errors", "shortcut": "Ctrl+5", "cmd": lambda: self._switch_tab("activity")},
            {"title": "Go to Statistics", "category": "Navigation", "keywords": "stats chart analytics trend", "shortcut": "Ctrl+6", "cmd": lambda: self._switch_tab("stats")},
            {"title": "Go to Settings", "category": "Navigation", "keywords": "token credentials quiet hours", "shortcut": "Ctrl+7", "cmd": lambda: self._switch_tab("settings")},
            {"title": "Stop Backup" if self.running else "Start Backup", "category": "Engine", "keywords": "run watch engine toggle", "shortcut": "", "cmd": self._stop_backup if self.running else self._start_backup},
            {"title": "Resume Transfers" if self.paused else "Pause Transfers", "category": "Engine", "keywords": "pause resume hold", "shortcut": "Ctrl+P", "cmd": self._pause_resume},
            {"title": "Snooze Backups for 15 Minutes", "category": "Engine", "keywords": "snooze pause timer 15m", "shortcut": "", "cmd": lambda: self._snooze_backup(15)},
            {"title": "Snooze Backups for 30 Minutes", "category": "Engine", "keywords": "snooze pause timer 30m", "shortcut": "", "cmd": lambda: self._snooze_backup(30)},
            {"title": "Snooze Backups for 1 Hour", "category": "Engine", "keywords": "snooze pause timer 1h 60m", "shortcut": "", "cmd": lambda: self._snooze_backup(60)},
            {"title": "Cancel Snooze / Resume Now", "category": "Engine", "keywords": "snooze cancel resume", "shortcut": "", "cmd": self._cancel_snooze},
            {"title": "Quick Upload File…", "category": "Engine", "keywords": "send file upload manual", "shortcut": "Ctrl+U", "cmd": self._quick_upload_file},
            {"title": "Zip & Upload Folder…", "category": "Engine", "keywords": "archive compress folder zip upload", "shortcut": "Ctrl+Shift+Z", "cmd": self._zip_and_upload_folder},
            {"title": "Toggle Telegram Auto-Split (>50 MB)", "category": "Engine", "keywords": "split large files 50mb parts chunk", "shortcut": "", "cmd": self._toggle_split_large_files},
            {"title": "Toggle Drive Folder Mirroring", "category": "Engine", "keywords": "google drive folder hierarchy tree mirror", "shortcut": "", "cmd": self._toggle_drive_mirror_folders},
            {"title": "Retry All Failed Uploads", "category": "Engine", "keywords": "retry failed error recover queue", "shortcut": "", "cmd": self._retry_all_failed},
            {"title": "Upload Existing / Scan Now", "category": "Engine", "keywords": "scan upload all folders", "shortcut": "", "cmd": self._upload_all},
            {"title": "Cycle Upload Speed Limit", "category": "Engine", "keywords": "bandwidth throttle mbps kbps", "shortcut": "", "cmd": self._cycle_quick_speed},
            {"title": "Cycle Daily Upload Quota", "category": "Engine", "keywords": "quota cap daily mb gb limit", "shortcut": "", "cmd": self._cycle_daily_quota},
            {"title": "Cycle Upload Queue Priority", "category": "Engine", "keywords": "priority order fifo smallest largest", "shortcut": "", "cmd": self._cycle_queue_priority},
            {"title": "Cycle New-File Upload Grace Delay", "category": "Engine", "keywords": "delay wait grace rename edit lock 3m 5m", "shortcut": "", "cmd": self._cycle_upload_delay},
            {"title": "Flush Waiting Grace-Delayed Files Now", "category": "Engine", "keywords": "grace delay wait upload now flush", "shortcut": "", "cmd": self._flush_grace_waits},
            {"title": "Cycle On-Battery Power Guard", "category": "Engine", "keywords": "battery ac power laptop guard saver", "shortcut": "", "cmd": self._cycle_power_guard},
            {"title": "Send Daily Telegram Digest Now", "category": "Tools", "keywords": "digest summary report telegram message", "shortcut": "", "cmd": lambda: self._send_telegram_digest_async(manual=True)},
            {"title": "Eco Sync Now (Wake & Upload)", "category": "Engine", "keywords": "eco sync wake upload now cpu", "shortcut": "", "cmd": self._trigger_eco_sync_now},
            {"title": "Switch to Real-Time Mode" if self.v_eco_mode.get() else "Enable Eco Sleep-Cycle Mode (30m / 2m)", "category": "Engine", "keywords": "eco sleep cycle power saver cpu ram 30m 2m", "shortcut": "", "cmd": self._toggle_eco_mode},
            {"title": "Trim Process Memory (Free Unused RAM)", "category": "System", "keywords": "ram memory trim gc free", "shortcut": "", "cmd": self._trim_ram_now},
            {"title": "Reassemble Split Telegram Parts…", "category": "Tools", "keywords": "join merge part001 split recover restore", "shortcut": "", "cmd": self._open_split_reassembler},
            {"title": "Backup Audit Report & Recent Transfers", "category": "Tools", "keywords": "report html markdown timeline history", "shortcut": "Ctrl+R", "cmd": self._open_backup_report},
            {"title": "Storage Footprint & Large-File Analyzer", "category": "Tools", "keywords": "disk size category 50mb", "shortcut": "", "cmd": self._open_storage_analyzer},
            {"title": "Detect Modified Since Backup", "category": "Tools", "keywords": "changed edited drift reupload hash", "shortcut": "Ctrl+M", "cmd": self._open_modified_detector},
            {"title": "Pending Files Explorer", "category": "Tools", "keywords": "unbacked queue missing", "shortcut": "", "cmd": self._open_pending_explorer},
            {"title": "Duplicate Files & Wasted-Space Finder", "category": "Tools", "keywords": "md5 dedupe copies", "shortcut": "", "cmd": self._open_duplicate_finder},
            {"title": "Configure Folder Rules & Telegram Topics", "category": "Tools", "keywords": "folder ignore rules thread topic routing", "shortcut": "Ctrl+2", "cmd": lambda: self._switch_tab("folders")},
            {"title": "System Health & Readiness Diagnostics", "category": "Tools", "keywords": "doctor check connectivity", "shortcut": "", "cmd": self._open_health_diagnostics},
            {"title": "Dry-Run Scan Preview", "category": "Tools", "keywords": "dry run test scan", "shortcut": "", "cmd": self._open_preview_scan},
            {"title": "Inspect / Forget Backup History", "category": "Tools", "keywords": "history prune missing", "shortcut": "", "cmd": self._open_history_inspector},
            {"title": f"Switch to {theme_target} Theme", "category": "Appearance", "keywords": "dark light mode colors", "shortcut": "Ctrl+Shift+T", "cmd": self._toggle_theme},
            {"title": "Keyboard Shortcuts & Quick Guide", "category": "Appearance", "keywords": "help shortcuts keys f1 guide", "shortcut": "F1", "cmd": self._open_shortcuts_modal},
            {"title": "Export Statistics CSV…", "category": "Data", "keywords": "csv report stats", "shortcut": "", "cmd": self._export_stats_csv_ui},
            {"title": "Export Configuration JSON…", "category": "Data", "keywords": "backup settings json", "shortcut": "", "cmd": self._export_config_ui},
            {"title": "Export Portable Vault Bundle (.zip)…", "category": "Data", "keywords": "vault recovery zip bundle migrate redact backup", "shortcut": "", "cmd": self._export_recovery_bundle_ui},
            {"title": "Restore Rolling Config Snapshot…", "category": "Data", "keywords": "rollback restore snapshot bak1 bak5 undo config", "shortcut": "", "cmd": self._open_snapshot_restore_modal},
            {"title": "Check for Updates (GitHub)", "category": "System", "keywords": "update upgrade release github version", "shortcut": "", "cmd": self._open_update_modal},
        ]

    def _open_command_palette(self):
        """Open a sleek keyboard-driven Quick Command Palette (Ctrl+K)."""
        prev = getattr(self, "_last_palette_dlg", None)
        if prev is not None:
            try:
                if prev.winfo_exists():
                    prev.destroy()
            except tk.TclError:
                pass
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("Command Palette")
        dlg.geometry("560x410")
        dlg.minsize(460, 320)
        dlg.configure(bg=C["card"])
        dlg.transient(self)
        try:
            x = self.winfo_rootx() + max(40, (self.winfo_width() - 560) // 2)
            y = self.winfo_rooty() + 72
            dlg.geometry(f"560x410+{x}+{y}")
        except tk.TclError:
            pass

        outer = tk.Frame(dlg, bg=C["card"], highlightbackground=C["accent"], highlightthickness=1)
        outer.pack(fill="both", expand=True)
        outer.grid_rowconfigure(1, weight=1)
        outer.grid_columnconfigure(0, weight=1)

        top = tk.Frame(outer, bg=C["card2"])
        top.grid(row=0, column=0, sticky="ew")
        top.grid_columnconfigure(0, weight=1)
        query_var = tk.StringVar()
        s_box, q_entry = self._make_search_box(top, query_var, width=40, font=("Segoe UI", 11), icon="⌘")
        s_box.grid(row=0, column=0, sticky="ew", padx=12, pady=10)
        tk.Label(top, text="↑↓ Navigate • Enter Run • Esc Close", font=("Segoe UI", 8), bg=C["card2"], fg=C["sub"]).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 8))

        list_frame = tk.Frame(outer, bg=C["card"])
        list_frame.grid(row=1, column=0, sticky="nsew", padx=10, pady=(6, 10))
        list_frame.grid_rowconfigure(0, weight=1)
        list_frame.grid_columnconfigure(0, weight=1)
        lb = tk.Listbox(
            list_frame,
            bg=C["bg"],
            fg=C["text"],
            selectbackground=C["active_nav"],
            selectforeground=C["accent"],
            activestyle="none",
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=C["border"],
            font=("Segoe UI", 10),
        )
        lb.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(list_frame, orient="vertical", command=lb.yview)
        sb.grid(row=0, column=1, sticky="ns")
        lb.configure(yscrollcommand=sb.set)

        all_entries = self._get_command_palette_entries()
        pal_state = {"visible": []}

        def _populate(*_a):
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            filtered = filter_command_palette_entries(all_entries, query_var.get())
            pal_state["visible"] = filtered
            lb.delete(0, "end")
            for ent in filtered:
                sc = f"   [{ent['shortcut']}]" if ent.get("shortcut") else ""
                lb.insert("end", f"  {ent['category']:<10} │  {ent['title']}{sc}")
            if filtered:
                lb.selection_clear(0, "end")
                lb.selection_set(0)
                lb.activate(0)

        def _run_selected(_event=None):
            sel = lb.curselection()
            idx = sel[0] if sel else (0 if pal_state["visible"] else None)
            if idx is None or idx >= len(pal_state["visible"]):
                return
            cmd = pal_state["visible"][idx].get("cmd")
            try:
                dlg.destroy()
            except tk.TclError:
                pass
            if callable(cmd):
                cmd()

        def _move_sel(delta: int):
            n = lb.size()
            if n <= 0:
                return "break"
            sel = lb.curselection()
            cur = sel[0] if sel else 0
            nxt = max(0, min(n - 1, cur + delta))
            lb.selection_clear(0, "end")
            lb.selection_set(nxt)
            lb.activate(nxt)
            lb.see(nxt)
            return "break"

        query_var.trace_add("write", _populate)
        q_entry.bind("<Down>", lambda _e: _move_sel(1))
        q_entry.bind("<Up>", lambda _e: _move_sel(-1))
        q_entry.bind("<Return>", _run_selected)
        q_entry.bind("<Escape>", lambda _e: dlg.destroy())
        lb.bind("<Double-1>", _run_selected)
        lb.bind("<Return>", _run_selected)
        lb.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

        dlg._palette_query_var = query_var
        dlg._palette_listbox = lb
        dlg._palette_state = pal_state
        dlg._palette_run = _run_selected
        self._last_palette_dlg = dlg
        _populate()
        try:
            q_entry.focus_set()
        except tk.TclError:
            pass

    def _open_shortcuts_modal(self):
        """Open a clean, theme-aware Keyboard Shortcuts & Quick Guide dialog (F1)."""
        prev = getattr(self, "_last_shortcuts_dlg", None)
        if prev is not None:
            try:
                if prev.winfo_exists():
                    prev.destroy()
            except tk.TclError:
                pass
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("Keyboard Shortcuts & Quick Guide")
        dlg.geometry("640x500")
        dlg.minsize(540, 400)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 10))
        tk.Label(hdr, text="⌨️  Keyboard Shortcuts & Quick Guide", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).pack(side="left")
        tk.Label(hdr, text=VERSION, font=("Consolas", 9, "bold"), bg=C["tag"], fg=C["accent"], padx=8, pady=3).pack(side="right")

        sf = ScrollableFrame(dlg, bg=C["bg"])
        sf.pack(fill="both", expand=True, padx=20, pady=(0, 12))
        body = sf.inner

        sections = [
            ("Navigation", C["accent"], [
                ("Ctrl+K", "Open Quick Command Palette"),
                ("Ctrl+1 – Ctrl+7", "Jump between sidebar pages"),
                ("Ctrl+F", "Focus Activity & Queue search box"),
            ]),
            ("Backup Engine & Uploads", C["accent2"], [
                ("Ctrl+U", "Quick Upload file(s) with priority"),
                ("Ctrl+Shift+Z", "Zip & Upload a folder (respecting active filters)"),
                ("Ctrl+P", "Pause or resume active transfers"),
            ]),
            ("Tools, Audits & Appearance", C["purple"], [
                ("Ctrl+M", "Detect files modified since backup"),
                ("Ctrl+R", "Open Backup Audit Report & Recent Transfers"),
                ("Ctrl+Shift+T", "Toggle Dark / Light theme"),
                ("F1", "Open this Keyboard Shortcuts Guide"),
            ]),
        ]

        for idx, (title, accent_c, items) in enumerate(sections):
            card = tk.Frame(body, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            card.grid(row=idx, column=0, sticky="ew", pady=(0, 10))
            card.grid_columnconfigure(1, weight=1)
            tk.Frame(card, bg=accent_c, height=3).grid(row=0, column=0, columnspan=2, sticky="ew")
            tk.Label(card, text=title.upper(), font=("Segoe UI", 8, "bold"), bg=C["card"], fg=accent_c).grid(row=1, column=0, columnspan=2, sticky="w", padx=14, pady=(10, 6))
            for r_i, (key_txt, desc_txt) in enumerate(items, start=2):
                tk.Label(
                    card,
                    text=key_txt,
                    font=("Consolas", 9, "bold"),
                    bg=C["tag"],
                    fg=C["text"],
                    padx=10,
                    pady=4,
                    highlightbackground=C["border"],
                    highlightthickness=1,
                ).grid(row=r_i, column=0, sticky="w", padx=(14, 12), pady=4)
                tk.Label(card, text=desc_txt, font=("Segoe UI", 9), bg=C["card"], fg=C["text"], anchor="w").grid(row=r_i, column=1, sticky="w", padx=(0, 14), pady=4)
            tk.Frame(card, bg=C["card"], height=8).grid(row=len(items) + 2, column=0)

        foot = tk.Frame(dlg, bg=C["bg"])
        foot.pack(fill="x", padx=20, pady=(0, 14))
        self._big_btn(foot, "⌘  Open Command Palette", lambda: (dlg.destroy(), self._open_command_palette()), bg=C["tag"], fg=C["accent"], padx=14, pady=7, font=("Segoe UI", 9, "bold")).pack(side="left")
        self._big_btn(foot, "Close", dlg.destroy, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=16, pady=7, font=("Segoe UI", 9, "bold")).pack(side="right")

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self._last_shortcuts_dlg = dlg

    def _open_split_reassembler(self):
        """Open a clean off-thread modal to join downloaded .part001/.part002 files."""
        prev = getattr(self, "_last_reassemble_dlg", None)
        if prev is not None:
            try:
                if prev.winfo_exists():
                    prev.destroy()
            except tk.TclError:
                pass
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("Reassemble Split Telegram Parts")
        dlg.geometry("620x420")
        dlg.minsize(520, 360)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)
        stop_ev = threading.Event()
        dlg.protocol("WM_DELETE_WINDOW", lambda: (stop_ev.set(), dlg.destroy()))

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 10))
        tk.Label(hdr, text="🧩  Reassemble Split Telegram Parts", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).pack(anchor="w")
        tk.Label(
            hdr,
            text="Select the first part (.part001) downloaded from Telegram to rebuild the original file with MD5 verification.",
            font=("Segoe UI", 9),
            bg=C["bg"],
            fg=C["sub"],
        ).pack(anchor="w", pady=(2, 0))

        card = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        card.pack(fill="x", padx=20, pady=(0, 10))
        card.grid_columnconfigure(0, weight=1)
        tk.Frame(card, bg=C["accent"], height=3).grid(row=0, column=0, sticky="ew")

        v_first = tk.StringVar()
        v_out = tk.StringVar()
        v_info = tk.StringVar(value="Choose a .part001 file to detect all contiguous parts in that folder.")
        r_state = {"parts": []}

        def _inspect_parts(*_a):
            p = v_first.get().strip()
            parts = discover_split_parts(p) if p else []
            r_state["parts"] = parts
            if not parts:
                v_info.set("No contiguous .part001/.part002 parts detected yet.")
                return
            tot_b = 0
            for pp in parts:
                try:
                    tot_b += os.path.getsize(pp)
                except OSError:
                    pass
            v_info.set(f"Detected {len(parts)} part(s) • Combined size: {format_bytes(tot_b)}")
            if not v_out.get().strip():
                m = re.match(r"^(.*)\.part\d{3,}$", parts[0], re.IGNORECASE)
                if m:
                    v_out.set(m.group(1))

        def _pick_first():
            p = filedialog.askopenfilename(
                parent=dlg,
                title="Select first split part (.part001)",
                filetypes=[("Split parts", "*.part*"), ("All files", "*.*")],
            )
            if p:
                v_first.set(p)
                _inspect_parts()

        def _pick_out():
            init_name = os.path.basename(v_out.get().strip() or "reassembled_file")
            p = filedialog.asksaveasfilename(parent=dlg, title="Save reassembled file as", initialfile=init_name)
            if p:
                v_out.set(p)

        tk.Label(card, text="FIRST SPLIT PART (.part001)", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).grid(row=1, column=0, sticky="w", padx=14, pady=(10, 2))
        row1 = tk.Frame(card, bg=C["card"])
        row1.grid(row=2, column=0, sticky="ew", padx=14)
        row1.grid_columnconfigure(0, weight=1)
        self._style_entry(tk.Entry(row1, textvariable=v_first, font=("Consolas", 9), bg=C["inp"], fg=C["text"], relief="flat")).grid(row=0, column=0, sticky="ew", ipady=6)
        self._big_btn(row1, "Browse…", _pick_first, bg=C["tag"], fg=C["text"], padx=10, pady=5, font=("Segoe UI", 8, "bold")).grid(row=0, column=1, padx=(6, 0))

        tk.Label(card, textvariable=v_info, font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["accent"]).grid(row=3, column=0, sticky="w", padx=14, pady=(6, 6))

        tk.Label(card, text="OUTPUT FILE PATH", font=("Segoe UI", 8, "bold"), bg=C["card"], fg=C["sub"]).grid(row=4, column=0, sticky="w", padx=14, pady=(4, 2))
        row2 = tk.Frame(card, bg=C["card"])
        row2.grid(row=5, column=0, sticky="ew", padx=14, pady=(0, 14))
        row2.grid_columnconfigure(0, weight=1)
        self._style_entry(tk.Entry(row2, textvariable=v_out, font=("Consolas", 9), bg=C["inp"], fg=C["text"], relief="flat")).grid(row=0, column=0, sticky="ew", ipady=6)
        self._big_btn(row2, "Save As…", _pick_out, bg=C["tag"], fg=C["text"], padx=10, pady=5, font=("Segoe UI", 8, "bold")).grid(row=0, column=1, padx=(6, 0))

        status_lbl = tk.Label(dlg, text="Ready.", font=("Segoe UI", 9), bg=C["bg"], fg=C["sub"], anchor="w")
        status_lbl.pack(fill="x", padx=20, pady=(0, 10))

        foot = tk.Frame(dlg, bg=C["bg"])
        foot.pack(fill="x", padx=20, pady=(0, 16))

        def _run_reassemble():
            parts = r_state["parts"] or discover_split_parts(v_first.get().strip())
            out_p = v_out.get().strip()
            if not parts:
                messagebox.showwarning("No parts", "Select a valid .part001 file first.", parent=dlg)
                return
            if not out_p:
                messagebox.showwarning("Output missing", "Choose an output file path first.", parent=dlg)
                return
            run_btn.configure(state="disabled")
            status_lbl.configure(text=f"⏳  Reassembling {len(parts)} part(s) off main thread…", fg=C["accent"])

            def _worker():
                try:
                    res = reassemble_split_parts(parts, out_p, stop_event=stop_ev)
                except Exception as exc:
                    def _err(e=exc):
                        if dlg.winfo_exists():
                            run_btn.configure(state="normal")
                            status_lbl.configure(text=f"❌  Reassembly failed: {e}", fg=C["err"])
                    self._post_ui(_err)
                    return

                def _done():
                    if not dlg.winfo_exists():
                        return
                    run_btn.configure(state="normal")
                    if res.get("cancelled"):
                        status_lbl.configure(text="⏹  Reassembly cancelled.", fg=C["warn"])
                        return
                    status_lbl.configure(
                        text=f"✅  Reassembled {res['parts_used']} part(s) → {format_bytes(res['total_bytes'])} • MD5: {res['md5'][:12]}…",
                        fg=C["done"],
                    )
                    self._log(f"🧩  Reassembled {os.path.basename(res['output_path'])} ({format_bytes(res['total_bytes'])}, MD5 {res['md5']})", "done")
                    self._show_toast("Split file reassembled", "done")

                self._post_ui(_done)

            threading.Thread(target=_worker, daemon=True).start()

        run_btn = self._big_btn(foot, "🧩  Reassemble File", _run_reassemble, bg=C["accent"], fg=C["btn_fg_dark"], hover=C["accent_hover"], padx=16, pady=8, font=("Segoe UI", 9, "bold"))
        run_btn.pack(side="left")
        self._big_btn(foot, "📂  Open Output Folder", lambda: open_in_explorer(os.path.dirname(v_out.get().strip()) or os.path.dirname(v_first.get().strip())), bg=C["tag"], fg=C["text"], padx=12, pady=8, font=("Segoe UI", 9)).pack(side="left", padx=(8, 0))
        self._big_btn(foot, "Close", lambda: (stop_ev.set(), dlg.destroy()), bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9)).pack(side="right")

        v_first.trace_add("write", _inspect_parts)
        dlg._reasm_first_var = v_first
        dlg._reasm_out_var = v_out
        dlg._reasm_info_var = v_info
        dlg._reasm_inspect = _inspect_parts
        dlg._reasm_state = r_state
        dlg.bind("<Escape>", lambda _e: (stop_ev.set(), dlg.destroy()))
        self._last_reassemble_dlg = dlg

    # ── Start / Stop / Eco Sleep-Cycle / Quick Upload / Async Scandir Scans ──

    def _current_eco_eval(self, now_ts: float | None = None) -> dict:
        q_sum = summarize_queue_items(self.queue_items)
        return evaluate_eco_cycle_state(
            enabled=bool(self.v_eco_mode.get()),
            state=self._eco_state,
            wake_interval_minutes=parse_eco_wake_minutes(self.v_eco_wake_label.get()),
            active_limit_minutes=parse_eco_active_minutes(self.v_eco_active_label.get()),
            cycle_started_at=self._eco_cycle_started_at,
            next_wake_at=self._eco_next_wake_at,
            active_queue_count=q_sum["pending"],
            scan_in_progress=self._scanning_folders,
            now_ts=now_ts,
        )

    def _refresh_ram_status(self):
        mb = get_process_memory_mb()
        if mb > 0:
            self.v_ram_status.set(f"{mb:.0f} MB")

    def _trim_ram_now(self):
        trim_process_memory(collect_gc=True)
        self._refresh_ram_status()
        ram_lbl = self.v_ram_status.get()
        self._log(f"🧹  Memory trimmed — working set: {ram_lbl}.", "sub")
        self._show_toast(f"RAM trimmed ({ram_lbl})", "done")

    def _cancel_eco_timer(self):
        if getattr(self, "_eco_after_id", None) is not None:
            try:
                self.after_cancel(self._eco_after_id)
            except tk.TclError:
                pass
            self._eco_after_id = None

    def _start_workers(self) -> bool:
        """Start enabled destination worker threads (Telegram Uploader / DriveUploader)."""
        self.cancel_event.clear()
        self._scan_stop.clear()
        self.limiter.reset()
        self.limiter.set_limit(self._current_limit())
        self.limiter.set_paused(False)
        sinks = []
        prio_mode = parse_queue_priority(self.v_queue_priority_label.get())
        if self.v_telegram_enabled.get():
            token = self.v_token.get().strip()
            chat = self.v_chat.get().strip()
            cbs = {
                "log": self._log,
                "stat": self._set_status,
                "count": self._on_upload,
                "skip": self._on_skip,
                "speed": self._on_speed,
                "item": self._on_queue_item,
                "is_online": self._is_network_available,
                "is_cancelled": lambda p: p in self.cancelled_paths,
            }
            raw_tpl = self.v_caption_template.get().replace("\\n", "\n")
            self.uploader = Uploader(
                token,
                chat,
                cbs,
                self.limiter,
                self.cancel_event,
                caption_template=raw_tpl,
                priority_mode=prio_mode,
                split_large_files=bool(self.v_split_large_files.get()),
                split_chunk_mb=clamp_split_chunk_mb(self.v_split_chunk_mb.get()),
                split_staging_dir=self._split_staging_dir,
                thread_id=parse_telegram_thread_id(self.v_telegram_thread_id.get()),
                folder_threads=dict(self.folder_threads),
                min_free_disk_mb=parse_min_free_disk_mb(self.v_min_free_disk_label.get()),
            )
            self.uploader.MAX_RETRIES = safe_int(self.v_retry_count.get(), 5, 1)
            self.uploader.DELAY = safe_float(self.v_retry_delay.get(), 1.5, 0.0)
            self.uploader.start()
            sinks.append(self.uploader)
        else:
            self.uploader = None

        if self.v_drive_enabled.get():
            try:
                self.drive_client = self.drive_client or GoogleDriveClient(self.v_drive_credentials.get().strip())
                drive_cbs = {
                    "log": self._log,
                    "stat": self._set_status,
                    "success": self._on_upload,
                    "skip": self._on_skip,
                    "item": self._on_queue_item,
                    "speed": self._on_speed,
                    "is_cancelled": lambda p: p in self.cancelled_paths,
                    "is_online": self._is_network_available,
                }
                self.drive_uploader = DriveUploader(
                    self.drive_client,
                    self.v_drive_folder_id.get(),
                    drive_cbs,
                    self.limiter,
                    self.cancel_event,
                    priority_mode=prio_mode,
                    mirror_folders=bool(self.v_drive_mirror_folders.get()),
                    watch_folders=list(self.watch_folders),
                )
                self.drive_uploader.max_retries = safe_int(self.v_retry_count.get(), 4, 1)
                self.drive_uploader.start()
                sinks.append(self.drive_uploader)
            except Exception as exc:
                self._log(f"❌  Google Drive setup failed: {exc}", "err")
                self._stop_workers()
                return False
        else:
            self.drive_uploader = None

        if not sinks:
            return False
        self.sinks = sinks
        return True

    def _start_observers(self):
        """Attach live watchdog observers to active folders (used in Real-Time mode)."""
        if self.observers:
            return
        file_filter = self._build_file_filter()
        watch_mod = self.v_watch_modified.get()
        delay_s = parse_upload_delay_seconds(self.v_upload_delay_label.get())
        self._watcher_stop = threading.Event()
        self._watchers = []
        for folder in self.watch_folders:
            if not os.path.isdir(folder):
                self._log(f"⚠  Missing: {folder}", "warn")
                continue
            h = FolderWatcher(
                self.sinks,
                file_filter.exts,
                self._log,
                self.v_stability_enabled.get(),
                self._stability_delay(),
                file_filter=file_filter,
                watch_modified=watch_mod,
                is_paused_cb=lambda f=folder: f in self.paused_folders,
                folder_destinations=dict(self.folder_destinations),
                folder_path=folder,
                tg_sink=self.uploader,
                drive_sink=self.drive_uploader,
                tg_enabled=self.v_telegram_enabled.get(),
                drive_enabled=self.v_drive_enabled.get(),
                folder_ignore_patterns=dict(self.folder_ignore_patterns),
                upload_delay=float(delay_s),
                stop_event=self._watcher_stop,
            )
            self._watchers.append(h)
            obs = Observer()
            obs.schedule(h, folder, recursive=self.v_sub.get())
            obs.start()
            self.observers.append(obs)

    def _stop_workers(self):
        """Stop observers and upload worker threads cleanly, flushing history once."""
        self.cancel_event.set()
        self._scan_stop.set()
        if getattr(self, "_watcher_stop", None) is not None:
            self._watcher_stop.set()
        self._watchers = []
        self.limiter.set_paused(False)
        for obs in self.observers:
            try:
                obs.stop()
                obs.join(timeout=3)
            except Exception:
                pass
        self.observers = []
        if self.uploader:
            self.uploader.stop()
            self.uploader.join(timeout=4)
            self.uploader = None
        if self.drive_uploader:
            self.drive_uploader.stop()
            self.drive_uploader.join(timeout=4)
            self.drive_uploader = None
        self.sinks = []

    def _enter_eco_sleep(self, reason: str = "idle"):
        """Tear down active workers & observers, trim RAM, and sleep until next scheduled wake."""
        if not self.running or not self.v_eco_mode.get():
            return
        self._cancel_eco_timer()
        self._stop_workers()
        self._eco_state = "sleeping"
        self._eco_cycle_started_at = None
        wake_m = parse_eco_wake_minutes(self.v_eco_wake_label.get())
        self._eco_next_wake_at = time.time() + wake_m * 60.0
        self.stats.flush()
        if len(self.queue_order) > 250:
            self.queue_order = self.queue_order[-250:]
            keep = set(self.queue_order)
            for stale in list(self.queue_items):
                if stale not in keep:
                    self.queue_items.pop(stale, None)
        trim_process_memory(collect_gc=True)
        if self.v_eco_power_throttle.get():
            apply_windows_eco_mode(True)
        self._refresh_ram_status()
        if not self.paused and not self._quiet_paused and not self._quota_paused and not self._snooze_paused:
            self.v_status.set(f"Eco Sleep ({format_eco_countdown(wake_m * 60)})")
        self.v_current.set("Deep Sleep (~0% CPU) — next sync in " + format_eco_countdown(wake_m * 60))
        self.v_destination.set("—")
        self._update_progress_bars(0.0)
        self._refresh_status_colors()
        why = "2-min CPU/RAM budget reached" if reason == "budget_reached" else ("cycle paused" if reason == "manual" else "sync complete")
        self._log(f"🔋  Entered Eco Deep Sleep ({why}) — next wake in {format_eco_wake_interval(wake_m)}.", "sub")
        self._eco_after_id = self.after(15000, self._eco_cycle_tick)

    def _wake_eco_cycle(self, reason: str = "scheduled", run_scan: bool = True, silent_empty: bool = False):
        """Wake from Eco Deep Sleep, start workers, run bounded sync cycle (<= active budget)."""
        if not self.running:
            return
        self._cancel_eco_timer()
        if not self.sinks:
            if not self._start_workers():
                self.running = False
                self._refresh_action_buttons()
                self._refresh_status_colors()
                return
        self._eco_state = "syncing"
        self._eco_cycle_started_at = time.time()
        self._eco_next_wake_at = None
        if self.v_eco_power_throttle.get():
            apply_windows_eco_mode(True)
        lim_m = parse_eco_active_minutes(self.v_eco_active_label.get())
        self.v_status.set("Syncing…" if lim_m <= 0 else f"Syncing ({lim_m}m cap)")
        self.v_current.set("Eco wake cycle active — scanning for new files")
        self._check_quiet_hours_now()
        self._check_daily_quota_now()
        self._check_power_guard_now()
        self._refresh_status_colors()
        if run_scan and not self.paused and not self._quiet_paused and not self._quota_paused and not self._snooze_paused and not self._power_paused:
            active_folders = [f for f in self.watch_folders if f not in self.paused_folders]
            if active_folders:
                delay_s = float(parse_upload_delay_seconds(self.v_upload_delay_label.get()))
                self._scan_folders_async(
                    active_folders,
                    label=f"eco sync ({reason})",
                    silent_empty=silent_empty,
                    min_mtime_age=delay_s,
                )
        self._eco_after_id = self.after(5000, self._eco_cycle_tick)

    def _eco_cycle_tick(self):
        self._eco_after_id = None
        if not self.running or not self.v_eco_mode.get() or self._quitting:
            return
        ev = self._current_eco_eval()
        if ev["state"] == "syncing":
            if ev["active_cap_reached"]:
                self._enter_eco_sleep("budget_reached")
                return
            if ev["should_sleep_idle"]:
                self._enter_eco_sleep("idle")
                return
            if not self.paused and not self._quiet_paused and not self._quota_paused and not self._snooze_paused:
                if ev["active_limit_minutes"] > 0:
                    self.v_status.set(f"Sync ({format_eco_countdown(ev['active_remaining_seconds'])} left)")
            if self._is_window_visible():
                self._refresh_dashboard_context()
            self._eco_after_id = self.after(5000, self._eco_cycle_tick)
            return

        # Sleeping
        if ev["should_wake"]:
            if self.paused or self._quiet_paused or self._quota_paused or self._snooze_paused:
                wake_m = parse_eco_wake_minutes(self.v_eco_wake_label.get())
                self._eco_next_wake_at = time.time() + wake_m * 60.0
                self._eco_after_id = self.after(15000, self._eco_cycle_tick)
                return
            self._wake_eco_cycle("scheduled", run_scan=True, silent_empty=True)
            return

        if not self.paused and not self._quiet_paused and not self._quota_paused and not self._snooze_paused:
            self.v_status.set(f"Eco Sleep ({format_eco_countdown(ev['sleep_remaining_seconds'])})")
        self._refresh_ram_status()
        if self._is_window_visible():
            self._refresh_dashboard_context()
        self._eco_after_id = self.after(15000, self._eco_cycle_tick)

    def _trigger_eco_sync_now(self):
        """Immediately wake Eco Sleep cycle (or run scan) for user-triggered sync."""
        if not self.running:
            self._start_backup()
            if self.running and not self.v_eco_mode.get():
                self._upload_all()
            return
        if self.v_eco_mode.get():
            if self._eco_state == "sleeping":
                self._wake_eco_cycle("manual", run_scan=True, silent_empty=False)
            else:
                self._eco_cycle_started_at = time.time()
                self._upload_all()
        else:
            self._upload_all()

    def _on_eco_setting_changed(self):
        self._save()
        self._apply_eco_runtime_mode()
        self._render_page()

    def _toggle_eco_mode(self):
        self.v_eco_mode.set(not bool(self.v_eco_mode.get()))
        self._save()
        self._apply_eco_runtime_mode()
        mode_name = "Eco Sleep-Cycle Mode" if self.v_eco_mode.get() else "Real-Time Watching"
        self._show_toast(f"Switched to {mode_name}", "done" if self.v_eco_mode.get() else "info")
        self._render_page()

    def _apply_eco_runtime_mode(self):
        apply_windows_eco_mode(bool(self.v_eco_power_throttle.get()))
        if not self.running:
            return
        if self.v_eco_mode.get():
            # Tear down continuous observers cleanly & switch into Eco sleep/sync cycle
            if self._watcher_stop is not None:
                self._watcher_stop.set()
            for obs in self.observers:
                try:
                    obs.stop()
                    obs.join(timeout=3)
                except Exception:
                    pass
            self.observers = []
            self._watchers = []
            if self._eco_state == "real_time":
                self._eco_state = "syncing"
                self._eco_cycle_started_at = time.time()
                self._eco_after_id = self.after(5000, self._eco_cycle_tick)
            self._log("🔋  Switched to Eco Sleep-Cycle Mode (~0% idle CPU/disk).", "accent2")
        else:
            self._cancel_eco_timer()
            self._eco_state = "real_time"
            self._eco_next_wake_at = None
            if not self.sinks:
                self._start_workers()
            self._start_observers()
            self.v_status.set("Watching…")
            self.v_current.set("Idle — watching for new files")
            self._refresh_status_colors()
            self._log("⚡  Switched to Real-Time Watching Mode.", "accent2")

    def _start_backup(self):
        if self.running:
            return
        self.paused = False
        self._quiet_paused = False
        self._quiet_override = False
        self._power_paused = False

        if not self.watch_folders:
            self._log("⚠  Add at least one folder first.", "warn")
            return
        if not self.v_telegram_enabled.get() and not self.v_drive_enabled.get():
            self._log("⚠  Enable Telegram Backup, Google Drive Backup, or both.", "warn")
            return
        if self.v_telegram_enabled.get() and not (self.v_token.get().strip() and self.v_chat.get().strip()):
            self._log("⚠  Telegram is enabled but token or chat ID is missing.", "warn")
            return
        if self.v_drive_enabled.get() and not self.v_drive_credentials.get().strip():
            self._log("⚠  Google Drive is enabled but credentials.json is missing.", "warn")
            return
        if self.v_drive_enabled.get() and not drive_available():
            self._log("⚠  " + drive_install_hint(), "warn")
            return

        apply_windows_eco_mode(bool(self.v_eco_power_throttle.get()))
        self.running = True
        self._last_auto_rescan = time.monotonic()

        file_filter = self._build_file_filter()
        enabled_names = []
        if self.v_telegram_enabled.get():
            enabled_names.append("Telegram")
        if self.v_drive_enabled.get():
            enabled_names.append("Google Drive")

        if self.v_eco_mode.get():
            wake_m = parse_eco_wake_minutes(self.v_eco_wake_label.get())
            cap_m = parse_eco_active_minutes(self.v_eco_active_label.get())
            cap_txt = f"{cap_m}m active cap" if cap_m > 0 else "unlimited cap"
            self._log(
                f"🔋  Eco Mode active ({len(self.watch_folders)} folder(s) • {', '.join(enabled_names)} • sync every {wake_m}m, {cap_txt}).",
                "done",
            )
            self._notify("Backup started (Eco Mode)", f"Syncs every {wake_m} min with {cap_txt}.")
            self._refresh_action_buttons()
            self._wake_eco_cycle("startup", run_scan=True, silent_empty=not bool(self.v_scan_on_startup.get()))
            self._network_tick()
            return

        if not self._start_workers():
            self.running = False
            return
        self._eco_state = "real_time"
        self._start_observers()
        self.v_status.set("Watching…")
        self.v_current.set("Idle — watching for new files")
        self._check_quiet_hours_now()
        self._check_daily_quota_now()
        self._check_power_guard_now()
        self._notify("Backup started", "TelegramBackup is now watching your folders.")
        self._network_tick()
        self._log(
            f"▶  {len(self.watch_folders)} folder(s) watched  •  {', '.join(enabled_names)}  •  "
            f"{'all types' if not file_filter.exts else str(len(file_filter.exts)) + ' ext'}"
            f"{'  •  Smart Ignore ON' if file_filter.smart_ignore else ''}",
            "done",
        )
        self._refresh_action_buttons()
        self._refresh_status_colors()
        if self.v_scan_on_startup.get():
            active_folders = [f for f in self.watch_folders if f not in self.paused_folders]
            if active_folders:
                self._scan_folders_async(active_folders, label="startup scan", silent_empty=True)

    def _stop_backup(self):
        self._cancel_eco_timer()
        self._stop_workers()
        self.running = False
        self.paused = False
        self._quiet_paused = False
        self._quiet_override = False
        self._quota_paused = False
        self._power_paused = False
        self._eco_state = "real_time"
        self._eco_cycle_started_at = None
        self._eco_next_wake_at = None
        self._cancel_snooze(silent=True)
        for zp in list(self._staged_archives):
            try:
                if os.path.isfile(zp):
                    os.unlink(zp)
            except OSError:
                pass
        self._staged_archives.clear()
        cleanup_stale_splits(self._split_staging_dir, 0.0)
        self.v_status.set("Stopped")
        self.v_current.set("Idle — backup stopped")
        self.v_destination.set("—")
        self._update_progress_bars(0.0)
        self._log("⏹  Stopped.", "warn")
        self._notify("Backup stopped", "TelegramBackup has stopped watching.")
        self._refresh_action_buttons()
        self._refresh_status_colors()

    def _refresh_action_buttons(self):
        C = self.C
        if hasattr(self, "btn_start_stop") and self.btn_start_stop.winfo_exists():
            if self.running:
                self.btn_start_stop.config(
                    text="⏹  Stop Backup", command=self._stop_backup, bg=C["err"], fg="white"
                )
                self.btn_start_stop._base_bg = C["err"]
                self.btn_start_stop._hover_bg = "#ef4444"
            else:
                self.btn_start_stop.config(
                    text="▶  Start Backup", command=self._start_backup, bg=C["accent"], fg=C["btn_fg_dark"]
                )
                self.btn_start_stop._base_bg = C["accent"]
                self.btn_start_stop._hover_bg = C["accent_hover"]
        if hasattr(self, "btn_pause") and self.btn_pause.winfo_exists():
            self.btn_pause.config(
                state="normal" if self.running else "disabled",
                text="▶  Resume" if self.paused else "⏸  Pause",
                bg=C["warn"] if self.paused else C["tag"],
                fg=C["btn_fg_dark"] if self.paused else C["text"],
            )
            self.btn_pause._base_bg = C["warn"] if self.paused else C["tag"]
        if hasattr(self, "btn_snooze") and self.btn_snooze.winfo_exists():
            self.btn_snooze.config(state="normal" if self.running else "disabled")

    def _restart_backup(self):
        self._stop_backup()
        self.after(300, self._start_backup)

    def _sinks_for_path(self, path_or_folder: str) -> list:
        """Return active upload sinks permitted for a folder or file path."""
        use_tg, use_gd = resolve_folder_route(
            path_or_folder,
            self.folder_destinations,
            self.watch_folders,
            tg_enabled=self.v_telegram_enabled.get(),
            drive_enabled=self.v_drive_enabled.get(),
        )
        chosen = []
        if use_tg and self.uploader is not None:
            chosen.append(self.uploader)
        if use_gd and self.drive_uploader is not None:
            chosen.append(self.drive_uploader)
        return chosen

    def _quick_upload_file(self):
        paths = filedialog.askopenfilenames(title="Select file(s) for Quick Upload")
        if not paths:
            return
        if not self.running:
            self._start_backup()
            if not self.running:
                messagebox.showwarning("Not configured", "Please configure at least one destination before uploading.")
                return
        elif self.v_eco_mode.get() and self._eco_state == "sleeping":
            self._wake_eco_cycle("quick_upload", run_scan=False, silent_empty=True)
        queued = 0
        for p in paths:
            if os.path.isfile(p):
                self.cancelled_paths.discard(p)
                for sink in self._sinks_for_path(p):
                    try:
                        sink.enqueue(p, priority=True)
                    except TypeError:
                        sink.enqueue(p)
                queued += 1
        self._log(f"⚡  Quick Upload queued {queued} file(s) to {len(self.sinks)} destination(s).", "accent")

    def _zip_and_upload_folder(self, folder: str | None = None):
        """Compress a folder (respecting active FileFilter) off-thread and upload with priority."""
        target = folder or filedialog.askdirectory(title="Select folder to Zip & Upload")
        if not target or not os.path.isdir(target):
            return
        if not self.running:
            self._start_backup()
            if not self.running:
                messagebox.showwarning("Not configured", "Please configure at least one destination before uploading.")
                return
        elif self.v_eco_mode.get() and self._eco_state == "sleeping":
            self._wake_eco_cycle("zip_upload", run_scan=False, silent_empty=True)
        min_disk = parse_min_free_disk_mb(self.v_min_free_disk_label.get())
        d_guard = evaluate_disk_space_guard(get_disk_free_mb(self._archive_staging_dir), min_disk)
        if d_guard["low"]:
            msg_disk = (
                f"Only {d_guard['free_label']} free on staging drive (below {format_min_free_disk_mb(min_disk)} safety guard). "
                "Free up space or lower the limit in Settings before zipping folders."
            )
            self._log(f"💾  Folder archive blocked: {msg_disk}", "warn")
            self._show_toast("Low staging disk space — archive skipped", "warn")
            messagebox.showwarning("Low disk space", msg_disk)
            return
        file_filter = self._build_file_filter()
        folder_ignores = dict(self.folder_ignore_patterns)
        recursive = self.v_sub.get()
        stop_ev = self._scan_stop
        folder_name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(os.path.abspath(target)) or "backup")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_zip = os.path.join(self._archive_staging_dir, f"{folder_name}_{stamp}.zip")
        self._log(f"📦  Creating filtered archive for '{os.path.basename(target) or target}'…", "accent2")
        self._show_toast(f"Compressing {os.path.basename(target) or target}…", "info")

        def _worker():
            try:
                res = create_folder_archive(target, out_zip, file_filter=file_filter, recursive=recursive, stop_event=stop_ev, folder_ignore_patterns=folder_ignores)
            except Exception as exc:
                self._post_ui(self._log, f"❌  Archive failed: {exc}", "err")
                self._post_ui(self._show_toast, f"Archive failed: {exc}", "err")
                return

            if res.get("cancelled"):
                self._post_ui(self._log, "⏹  Folder archive cancelled.", "warn")
                return
            if res.get("files_added", 0) == 0 or not res.get("zip_path"):
                self._post_ui(self._log, "⚠  No eligible files matched current filters to archive.", "warn")
                self._post_ui(self._show_toast, "No eligible files to archive", "warn")
                return

            def _enqueue_zip():
                zpath = res["zip_path"]
                sinks = self._sinks_for_path(target) or list(self.sinks)
                dest_names = set()
                for s in sinks:
                    if s is self.uploader:
                        dest_names.add("Telegram")
                    elif s is self.drive_uploader:
                        dest_names.add("Google Drive")
                if dest_names:
                    self._staged_archives[zpath] = dest_names
                self.cancelled_paths.discard(zpath)
                for sink in sinks:
                    try:
                        sink.enqueue(zpath, priority=True)
                    except TypeError:
                        sink.enqueue(zpath)
                note = f" ({res['files_added']:,} files → {format_bytes(res['zip_bytes'])})"
                if res.get("oversized_tg") and self.v_telegram_enabled.get():
                    self._log(f"⚠  Archive exceeds Telegram 50 MB limit{note}; Drive will still upload if enabled.", "warn")
                else:
                    self._log(f"📦  Archive queued with priority: {os.path.basename(zpath)}{note}", "done")
                self._show_toast(
                    f"Queued {os.path.basename(zpath)}{note}",
                    "done",
                    action_label="View Queue →",
                    action_cmd=lambda: self._switch_tab("activity"),
                )

            self._post_ui(_enqueue_zip)

        threading.Thread(target=_worker, daemon=True).start()

    def _upload_all(self):
        if not self.running:
            self._log("⚠  Start backup first.", "warn")
            return
        if self.v_eco_mode.get() and self._eco_state == "sleeping":
            self._wake_eco_cycle("manual", run_scan=True, silent_empty=False)
            return
        active_folders = [f for f in self.watch_folders if f not in self.paused_folders]
        if not active_folders:
            self._log("⚠  All watched folders are currently paused.", "warn")
            return
        self._scan_folders_async(active_folders, label=f"{len(active_folders)} folder(s)")

    def _scan_folders_async(
        self,
        folders: list[str],
        label: str = "folders",
        silent_empty: bool = False,
        min_mtime_age: float = 0.0,
    ):
        """Async os.scandir() upload scanner — never freezes UI even on 100k+ files."""
        self._last_auto_rescan = time.monotonic()
        self._scanning_folders = True
        file_filter = self._build_file_filter()
        recursive = self.v_sub.get()
        folder_dests = dict(self.folder_destinations)
        folder_ignores = dict(self.folder_ignore_patterns)
        tg_enabled = self.v_telegram_enabled.get()
        drive_enabled = self.v_drive_enabled.get()
        tg_sink = self.uploader
        gd_sink = self.drive_uploader
        stop_ev = self._scan_stop
        min_age = max(0.0, float(min_mtime_age or 0.0))
        if not silent_empty:
            self._log(f"🔍  Scanning {label} in background…", "accent2")

        def worker():
            queued = 0
            skipped = 0
            deferred = 0
            now_scan = time.time()
            try:
                for folder in folders:
                    if stop_ev.is_set():
                        break
                    use_tg, use_gd = resolve_folder_route(
                        folder,
                        folder_dests,
                        tg_enabled=tg_enabled,
                        drive_enabled=drive_enabled,
                    )
                    folder_sinks = []
                    if use_tg and tg_sink is not None:
                        folder_sinks.append(tg_sink)
                    if use_gd and gd_sink is not None:
                        folder_sinks.append(gd_sink)
                    if not folder_sinks:
                        continue
                    eff_filter = resolve_folder_filter(folder, file_filter, folder_ignores)
                    skip_dir = lambda d, ef=eff_filter: not ef.should_descend(d)
                    for fpath in iter_files_scandir(folder, recursive=recursive, stop_event=stop_ev, skip_dir_cb=skip_dir):
                        ok, _reason = eff_filter.should_include_file(fpath)
                        if not ok:
                            skipped += 1
                            continue
                        if min_age > 0.0:
                            try:
                                mtime = os.path.getmtime(fpath)
                                if (now_scan - mtime) < min_age:
                                    deferred += 1
                                    continue
                            except OSError:
                                continue
                        for sink in folder_sinks:
                            sink.enqueue(fpath)
                        queued += 1
                        if queued % 500 == 0:
                            self._log(f"📤  Scanning {label}… queued {queued:,} files so far", "sub")
            finally:
                self._scanning_folders = False
            if queued > 0 or not silent_empty:
                def_note = f" ({deferred:,} brand-new deferred by grace delay)" if deferred else ""
                self._log(
                    f"📤  Scan complete ({label}): queued {queued:,} file(s)"
                    + (f" ({skipped:,} filtered out)" if skipped else "")
                    + def_note + ".",
                    "accent2",
                )

        threading.Thread(target=worker, daemon=True).start()

    def _auto_rescan_tick(self):
        try:
            mins = parse_rescan_interval(self.v_auto_rescan_label.get())
            active_folders = [f for f in self.watch_folders if f not in self.paused_folders]
            if should_run_scheduled_scan(
                self.running,
                self.paused,
                self._quiet_paused,
                self.v_sched_scan_enabled.get(),
                self.v_sched_scan_time.get(),
                self._last_scheduled_scan_date,
                weekdays_only=self.v_sched_scan_weekdays.get(),
            ):
                self._last_scheduled_scan_date = date.today().isoformat()
                if active_folders and self.sinks:
                    self._scan_folders_async(
                        active_folders,
                        label=f"daily schedule ({self.v_sched_scan_time.get().strip()})",
                        silent_empty=True,
                    )
            elif should_run_auto_rescan(
                self.running,
                self.paused,
                self._quiet_paused,
                mins,
                self._last_auto_rescan,
            ):
                if active_folders and self.sinks:
                    self._scan_folders_async(
                        active_folders,
                        label=f"auto-rescan ({format_rescan_interval(mins)})",
                        silent_empty=True,
                    )
                else:
                    self._last_auto_rescan = time.monotonic()
            q_sum = summarize_queue_items(self.queue_items)
            retry_mins = parse_auto_retry_minutes(self.v_auto_retry_label.get())
            if should_auto_retry_failed(
                self.running,
                self.paused,
                self._quiet_paused,
                self._quota_paused,
                self._snooze_paused,
                self.network_last,
                retry_mins,
                self._last_auto_retry_failed,
                q_sum["errors"],
            ):
                self._retry_all_failed(auto=True)
            if should_send_daily_digest(
                self.v_daily_digest_enabled.get(),
                self.v_daily_digest_time.get(),
                self._last_digest_date,
                weekdays_only=self.v_daily_digest_weekdays.get(),
                tg_enabled=self.v_telegram_enabled.get(),
                tg_configured=bool(self.v_token.get().strip() and self.v_chat.get().strip()),
            ):
                self._send_telegram_digest_async(manual=False)
            self.after(30000, self._auto_rescan_tick)
        except tk.TclError:
            pass

    def _open_preview_scan(self):
        """Open a non-destructive Dry-Run Scan Preview dialog off the main thread."""
        if not self.watch_folders:
            messagebox.showinfo("No folders", "Add at least one folder in Backup Sources first.")
            return
        C = self.C
        dlg = tk.Toplevel(self)
        dlg.title("Dry-Run Backup Preview")
        dlg.geometry("700x500")
        dlg.minsize(560, 400)
        dlg.configure(bg=C["bg"])
        dlg.transient(self)
        stop_ev = threading.Event()
        dlg.protocol("WM_DELETE_WINDOW", lambda: (stop_ev.set(), dlg.destroy()))

        hdr = tk.Frame(dlg, bg=C["bg"])
        hdr.pack(fill="x", padx=20, pady=(16, 8))
        tk.Label(hdr, text="🔎  Dry-Run Backup Preview", font=("Segoe UI", 15, "bold"), bg=C["bg"], fg=C["text"]).pack(anchor="w")
        status_lbl = tk.Label(hdr, text="⏳  Scanning folders without uploading…", font=("Segoe UI", 9), bg=C["bg"], fg=C["accent"])
        status_lbl.pack(anchor="w", pady=(2, 0))

        cards_row = tk.Frame(dlg, bg=C["bg"])
        cards_row.pack(fill="x", padx=20, pady=(4, 10))
        cards_row.grid_columnconfigure((0, 1, 2, 3), weight=1)
        metric_vars = {
            "eligible": tk.StringVar(value="…"),
            "dups": tk.StringVar(value="…"),
            "filtered": tk.StringVar(value="…"),
            "oversized": tk.StringVar(value="…"),
        }
        for col, (key, title, clr) in enumerate([
            ("eligible", "WOULD UPLOAD", C["done"]),
            ("dups", "ALREADY BACKED UP", C["sub"]),
            ("filtered", "FILTERED OUT", C["warn"]),
            ("oversized", ">50 MB (TG SKIP)", C["err"]),
        ]):
            card = tk.Frame(cards_row, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
            card.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 4, 0))
            tk.Label(card, textvariable=metric_vars[key], font=("Consolas", 14, "bold"), bg=C["card"], fg=clr).pack(pady=(8, 2))
            tk.Label(card, text=title, font=("Segoe UI", 7, "bold"), bg=C["card"], fg=C["sub"]).pack(pady=(0, 8))

        detail_lbl = tk.Label(dlg, text="", font=("Segoe UI", 9), bg=C["bg"], fg=C["sub"], anchor="w", justify="left")
        detail_lbl.pack(fill="x", padx=20, pady=(0, 6))

        list_frame = tk.Frame(dlg, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        list_frame.pack(fill="both", expand=True, padx=20, pady=(0, 12))
        sample_box = scrolledtext.ScrolledText(
            list_frame, bg=C["bg"], fg=C["text"], font=("Consolas", 9), relief="flat", bd=0, state="disabled", wrap="none"
        )
        sample_box.pack(fill="both", expand=True, padx=8, pady=8)

        btn_row = tk.Frame(dlg, bg=C["bg"])
        btn_row.pack(fill="x", padx=20, pady=(0, 16))
        queue_btn = self._big_btn(
            btn_row,
            "📤  Upload Eligible Now",
            lambda: (dlg.destroy(), self._upload_all()),
            bg=C["accent"],
            fg=C["btn_fg_dark"],
            hover=C["accent_hover"],
            padx=14,
            pady=8,
            font=("Segoe UI", 9, "bold"),
            state="disabled",
        )
        queue_btn.pack(side="left", padx=(0, 8))
        self._big_btn(
            btn_row,
            "📋  Inspect Pending…",
            lambda: (stop_ev.set(), dlg.destroy(), self._open_pending_explorer()),
            bg=C["tag"],
            fg=C["accent"],
            padx=12,
            pady=8,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="left")
        self._big_btn(
            btn_row, "Close", lambda: (stop_ev.set(), dlg.destroy()),
            bg=C["tag"], fg=C["text"], padx=14, pady=8, font=("Segoe UI", 9),
        ).pack(side="right")

        active_folders = [f for f in self.watch_folders if f not in self.paused_folders] or list(self.watch_folders)
        file_filter = self._build_file_filter()
        recursive = self.v_sub.get()
        tg_enabled = self.v_telegram_enabled.get()
        drive_enabled = self.v_drive_enabled.get()
        split_enabled = bool(self.v_split_large_files.get())
        folder_dests = dict(self.folder_destinations)
        folder_ignores = dict(self.folder_ignore_patterns)
        if self.uploader and hasattr(self.uploader, "history"):
            with self.uploader.history._lock:
                tg_hist = set(self.uploader.history._items)
        else:
            tg_hist = load_hist(HISTORY_FILE) if tg_enabled else set()
        if self.drive_uploader:
            with self.drive_uploader._history_lock:
                gd_hist = set(self.drive_uploader.uploaded)
        else:
            try:
                from drive_backup import DRIVE_HISTORY_FILE, _load_history
                gd_hist = _load_history(DRIVE_HISTORY_FILE) if drive_enabled else set()
            except Exception:
                gd_hist = set()

        def _render_result(res: dict):
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            metric_vars["eligible"].set(f"{res['eligible_files']:,}")
            metric_vars["dups"].set(f"{res['duplicate_files']:,}")
            metric_vars["filtered"].set(f"{res['filtered_out']:,}")
            metric_vars["oversized"].set(f"{res['oversized_telegram']:,}")
            status_lbl.configure(
                text=f"✅  Scanned {res['total_files']:,} files ({format_bytes(res['total_bytes'])})  •  "
                     f"Pending upload size: {format_bytes(res['eligible_bytes'])}",
                fg=C["done"],
            )
            reasons = res["filtered_reasons"]
            pruned_txt = f"  •  Pruned dirs: {res.get('pruned_dirs', 0):,}" if res.get("pruned_dirs") else ""
            age_txt = f"  •  Age cutoff: {reasons.get('max_age', 0):,}" if reasons.get("max_age") else ""
            detail_lbl.configure(
                text=f"Filter breakdown — Ignored: {reasons.get('ignored', 0):,}  •  Extension: {reasons.get('ext', 0):,}  •  "
                     f"Size bounds: {reasons.get('min_size', 0) + reasons.get('max_size', 0):,}{age_txt}  •  Empty: {res['empty_files']:,}{pruned_txt}"
            )
            sample_box.configure(state="normal")
            sample_box.delete("1.0", "end")
            if res["sample_eligible"]:
                sample_box.insert("end", f"Sample files ready to upload (showing {len(res['sample_eligible'])} of {res['eligible_files']:,}):\n\n")
                for entry in res["sample_eligible"]:
                    note = "  [Drive only: >50 MB]" if entry["oversized_tg"] else ("  [Telegram Auto-Split]" if entry.get("split_tg") else "")
                    sample_box.insert("end", f"  {format_bytes(entry['size']):>10}  {entry['path']}{note}\n")
            else:
                sample_box.insert("end", "No new files pending upload — everything eligible is already backed up.")
            sample_box.configure(state="disabled")
            if res["eligible_files"] > 0 and self.running:
                queue_btn.configure(state="normal")

        split_enabled = bool(self.v_split_large_files.get())
        folder_ignores = dict(self.folder_ignore_patterns)

        def _worker():
            res = preview_backup_scan(
                active_folders,
                file_filter,
                recursive=recursive,
                tg_history=tg_hist,
                drive_history=gd_hist,
                tg_enabled=tg_enabled,
                drive_enabled=drive_enabled,
                stop_event=stop_ev,
                folder_destinations=folder_dests,
                split_large_files=split_enabled,
                folder_ignore_patterns=folder_ignores,
            )
            if not stop_ev.is_set():
                self._post_ui(_render_result, res)

        threading.Thread(target=_worker, daemon=True).start()

    # ── Callbacks ─────────────────────────────────────────────────────────────

    def _on_upload(self, n=1):
        self._post_ui(self._upload_ui, n)

    def _upload_ui(self, n=1):
        self.n_uploaded += n
        self.v_uploaded.set(str(self.n_uploaded))

    def _on_skip(self, reason):
        self._post_ui(self._skip_ui, reason)

    def _skip_ui(self, reason):
        self.n_skipped += 1
        self.stats.record_skip()
        self.v_skipped.set(str(self.n_skipped))
        if reason == "size":
            self.n_size += 1
            self.v_size_skip.set(str(self.n_size))
        elif reason == "error":
            self.n_err += 1
            self.stats.record_error()
            self.v_err_skip.set(str(self.n_err))
        elif reason == "dup":
            self.n_dup += 1
            self.v_dup_skip.set(str(self.n_dup))

    def _on_speed(self, bps):
        self._post_ui(self._speed_ui, float(bps or 0.0))

    def _speed_ui(self, bps):
        self._last_bps = bps
        self.speed_hist.append(bps)
        non_zero = [v for v in self.speed_hist if v > 0]
        avg = sum(non_zero) / max(1, len(non_zero))
        peak = max(self.speed_hist or [0.0])
        lbl = f"{bps / 1024:.1f} KB/s" if bps < 1048576 else f"{bps / 1048576:.2f} MB/s"
        self.v_speed.set(lbl)
        self.v_speed_pill.set(f"⚡ {lbl}")
        self.v_avg_speed.set(format_bytes(avg) + "/s")
        self.v_peak_speed.set(format_bytes(peak) + "/s")
        if self._current_item_size > 0 and 0.0 < self.current_progress < 1.0:
            rem = max(0.0, self._current_item_size * (1.0 - self.current_progress))
            self.v_eta.set(estimate_eta(rem, bps))
        self.v_summary.set(f"Queue: {self.v_queue.get()}  •  Speed: {lbl}  •  Health: {self.v_health.get()}")
        if hasattr(self, "graph") and self.graph.winfo_exists():
            self.graph.push(bps)

    # ── Async os.scandir() File Counting (no UI freezes on 100k+ files) ───────

    def _update_fc_async(self):
        if self._counting_files:
            return
        self._counting_files = True
        folders = list(self.watch_folders)
        recursive = self.v_sub.get()
        file_filter = self._build_file_filter()
        tg_enabled = self.v_telegram_enabled.get()
        drive_enabled = self.v_drive_enabled.get()
        split_enabled = bool(self.v_split_large_files.get())
        folder_dests = dict(self.folder_destinations)
        folder_ignores = dict(self.folder_ignore_patterns)
        if self.uploader and hasattr(self.uploader, "history"):
            with self.uploader.history._lock:
                tg_hist_snap = set(self.uploader.history._items)
        else:
            tg_hist_snap = None
        if self.drive_uploader:
            with self.drive_uploader._history_lock:
                gd_hist_snap = set(self.drive_uploader.uploaded)
        else:
            gd_hist_snap = None

        def worker():
            counts = {}
            coverages = {}
            total = 0
            total_eligible = 0
            total_backed = 0
            total_pending = 0
            try:
                tg_hist = tg_hist_snap if tg_hist_snap is not None else (load_hist(HISTORY_FILE) if tg_enabled else set())
                if gd_hist_snap is not None:
                    gd_hist = gd_hist_snap
                elif drive_enabled:
                    try:
                        from drive_backup import DRIVE_HISTORY_FILE, _load_history
                        gd_hist = _load_history(DRIVE_HISTORY_FILE)
                    except Exception:
                        gd_hist = set()
                else:
                    gd_hist = set()
                tg_paths, gd_paths = extract_history_paths(tg_hist, gd_hist)
                for folder in folders:
                    cov = compute_folder_coverage(
                        folder,
                        file_filter,
                        recursive=recursive,
                        tg_paths=tg_paths,
                        gd_paths=gd_paths,
                        tg_enabled=tg_enabled,
                        drive_enabled=drive_enabled,
                        stop_event=self._scan_stop,
                        folder_destinations=folder_dests,
                        split_large_files=split_enabled,
                        folder_ignore_patterns=folder_ignores,
                    )
                    counts[folder] = cov["total_files"]
                    coverages[folder] = cov
                    total += cov["total_files"]
                    total_eligible += cov["eligible_files"]
                    total_backed += cov["backed_up_files"]
                    total_pending += cov["pending_files"]
            finally:
                def _apply():
                    self._counting_files = False
                    self.folder_counts = counts
                    self.folder_coverage = coverages
                    n = len(self.watch_folders)
                    self.v_folders_n.set(f"{n} folder{'s' if n != 1 else ''}")
                    self.v_folders_badge.set(str(n) if n > 0 else "")
                    self.v_files_n.set(f"{total:,} file{'s' if total != 1 else ''}")
                    if total_eligible > 0:
                        cov_pct = (total_backed / total_eligible) * 100.0
                        self._overall_coverage_pct = cov_pct
                        self._overall_coverage_ready = True
                        if total_pending > 0:
                            self.v_coverage_n.set(f"Coverage: {cov_pct:.0f}% • {total_pending:,} pending")
                        else:
                            self.v_coverage_n.set(f"Coverage: 100% ({total_backed:,} backed up)")
                    elif n > 0:
                        self._overall_coverage_pct = 0.0
                        self._overall_coverage_ready = False
                        self.v_coverage_n.set("Coverage: 0 eligible files")
                    else:
                        self._overall_coverage_pct = 0.0
                        self._overall_coverage_ready = False
                        self.v_coverage_n.set("Add a folder to track coverage")
                    self._refresh_dash_coverage_bar()
                    if self._active_tab == "folders" and hasattr(self, "_folders_container"):
                        try:
                            if self._folders_container.winfo_exists():
                                self._render_folder_dash(self._folders_container)
                        except tk.TclError:
                            pass
                    self._recompute_health_status()
                    self._last_fc_update_ts = time.monotonic()
                    self._refresh_ram_status()
                self._post_ui(_apply)

        threading.Thread(target=worker, daemon=True).start()

    def _update_fc(self):
        self._update_fc_async()

    def _is_window_visible(self) -> bool:
        try:
            return self.state() not in ("withdrawn", "iconic")
        except tk.TclError:
            return False

    def _refresh_fc(self):
        if self._quitting:
            return
        if self._is_window_visible() and self._active_tab in {"main", "folders"}:
            if (time.monotonic() - self._last_fc_update_ts) >= 300.0 or not self.folder_counts:
                self._update_fc_async()
        self.after(600000, self._refresh_fc)

    # ── System Tray (uses bundled app_icon.ico with Pillow fallback) ──────────

    def _load_tray_image(self):
        ico = resource_path(os.path.join("assets", "app_icon.ico"))
        if os.path.isfile(ico) and Image is not None:
            try:
                with Image.open(ico) as im:
                    return im.convert("RGBA").resize((64, 64))
            except Exception:
                pass
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([4, 4, 60, 60], fill="#00e5b0")
        return img

    def _sync_tray_tooltip(self):
        icon = getattr(self, "tray_icon", None)
        if not icon:
            return
        try:
            pending = self.v_queue.get()
            if not self.running:
                state = "Stopped"
            elif self._snooze_paused:
                snz = evaluate_snooze_state(self._snooze_until)
                state = f"Snoozed ({snz['remaining_label']})"
            elif self._quiet_paused:
                state = "Quiet Hours"
            elif self.paused:
                state = "Paused"
            elif self.v_health.get() == "Offline":
                state = "Offline"
            else:
                state = f"Watching ({pending} pending)" if pending not in {"", "0"} else "Watching"
            icon.title = f"{APP_NAME} {VERSION} — {state}"
        except Exception:
            pass

    def _start_tray(self):
        if not TRAY_OK or self.tray_icon:
            return
        try:
            img = self._load_tray_image()
            menu = pystray.Menu(
                pystray.MenuItem(f"📡 TelegramBackup {VERSION}", None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Open", self._tray_open, default=True),
                pystray.MenuItem("⚡ Sync Now", lambda _i, _it: self.after(0, self._trigger_eco_sync_now)),
                pystray.MenuItem("Pause / Resume", lambda _i, _it: self.after(0, self._pause_resume)),
                pystray.MenuItem("Snooze 15 min", lambda _i, _it: self.after(0, lambda: self._snooze_backup(15))),
                pystray.MenuItem("Snooze 30 min", lambda _i, _it: self.after(0, lambda: self._snooze_backup(30))),
                pystray.MenuItem("Snooze 1 hour", lambda _i, _it: self.after(0, lambda: self._snooze_backup(60))),
                pystray.MenuItem("Stop", lambda _i, _it: self.after(0, self._stop_backup)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", self._tray_quit),
            )
            self.tray_icon = pystray.Icon(APP_NAME, img, f"{APP_NAME} {VERSION}", menu)
            self._sync_tray_tooltip()
            threading.Thread(target=self.tray_icon.run, daemon=True).start()
        except Exception as e:
            print(f"Tray: {e}")

    def _tray_open(self, _i=None, _it=None):
        def _show():
            self.deiconify()
            self.lift()
            self.focus_force()
            self._refresh_ram_status()
            if (time.monotonic() - self._last_fc_update_ts) > 300.0 or not self.folder_counts:
                self._update_fc_async()
        self.after(0, _show)

    def _tray_quit(self, _i=None, _it=None):
        self._quitting = True
        self.after(0, self._full_quit)

    # ── Close & Shutdown ──────────────────────────────────────────────────────

    def _on_close(self):
        if self._quitting:
            self._full_quit()
            return
        if self.v_min_tray.get():
            if TRAY_OK:
                self.withdraw()
                if not self.tray_icon:
                    self._start_tray()
                self._log("🔔  Minimized to tray. Right-click tray icon to open.", "sub")
            else:
                self.iconify()
                self._log("🔔  Minimized to taskbar. (pip install pystray for tray icon)", "sub")
            trim_process_memory(collect_gc=True)
            return
        if self.v_bg_mode.get() and self.running:
            self.withdraw()
            if TRAY_OK and not self.tray_icon:
                self._start_tray()
            self._log("🔄  Running in background.", "sub")
            return
        self._full_quit()

    def _full_quit(self):
        self._quitting = True
        self._dismiss_toast()
        self._scan_stop.set()
        self._save()
        self.stats.flush()
        if self.running:
            self._stop_backup()
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.destroy()

    # ── Log helpers ───────────────────────────────────────────────────────────

    def _log(self, msg, tag="text"):
        ts = datetime.now().strftime("%H:%M:%S")
        with self.log_lock:
            self._log_lines.append((ts, msg, tag))
            if len(self._log_lines) > 600:
                self._log_lines = self._log_lines[-600:]
        self._post_ui(self._append_log_ui, ts, msg, tag)

    def _append_log_ui(self, ts, msg, tag):
        if not hasattr(self, "log_box") or not self.log_box.winfo_exists():
            return
        if self._active_tab == "main" and self._dash_log_errors_only.get():
            if tag not in {"err", "warn"}:
                return
        if self._active_tab != "main" and (self._log_search.get().strip() or self._log_filter.get() != "All"):
            self._repopulate_log()
            return
        self.log_box.config(state="normal")
        self.log_box.insert("end", f"[{ts}] ", "sub")
        self.log_box.insert("end", f"{msg}\n", tag)
        self.log_box.see("end")
        self.log_box.config(state="disabled")

    def _repopulate_log(self):
        if not hasattr(self, "log_box") or not self.log_box.winfo_exists():
            return
        self.log_box.config(state="normal")
        self.log_box.delete("1.0", "end")
        dash_err_only = self._active_tab == "main" and bool(self._dash_log_errors_only.get())
        query = "" if self._active_tab == "main" else self._log_search.get().strip().lower()
        severity = "All" if self._active_tab == "main" else self._log_filter.get()
        allowed = {"Info": "sub", "Success": "done", "Warning": "warn", "Error": "err"}
        with self.log_lock:
            lines = list(self._log_lines[-300:])
        for ts, msg, tag in lines:
            if dash_err_only and tag not in {"err", "warn"}:
                continue
            if query and query not in msg.lower():
                continue
            if severity != "All" and tag != allowed.get(severity):
                continue
            self.log_box.insert("end", f"[{ts}] ", "sub")
            self.log_box.insert("end", f"{msg}\n", tag)
        self.log_box.see("end")
        self.log_box.config(state="disabled")

    def _copy_log(self):
        if not hasattr(self, "log_box") or not self.log_box.winfo_exists():
            return
        text = self.log_box.get("1.0", "end-1c")
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update_idletasks()
        self._show_toast("Activity log copied to clipboard", "done")

    def _export_log(self):
        path = filedialog.asksaveasfilename(
            title="Export TelegramBackup activity log",
            defaultextension=".txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(self.log_box.get("1.0", "end-1c"))
            self._log(f"Exported activity log to {os.path.basename(path)}", "sub")
        except OSError as exc:
            self._log(f"Could not export log: {exc}", "err")

    def _clear_log(self):
        with self.log_lock:
            self._log_lines = []
        if hasattr(self, "log_box") and self.log_box.winfo_exists():
            self.log_box.config(state="normal")
            self.log_box.delete("1.0", "end")
            self.log_box.config(state="disabled")

    # ── Config serialization & launch ─────────────────────────────────────────

    def _next(self, i):
        self.step_done[i] = True
        self._save()
        self._goto(i + 1)

    def _launch(self):
        self._save()
        if self.v_autostart.get():
            set_autostart(True, minimized=self.v_start_minimized.get())
        for i in range(8):
            self.step_done[i] = True
        self.cur_step = 8
        self._active_tab = "main"
        self._build_sidebar()
        self._render_page()
        self.after(300, self._start_backup)
        if self.v_bg_mode.get() and TRAY_OK:
            self.after(700, self._start_tray)

    def _collect_config_dict(self) -> dict:
        return {
            "token": self.v_token.get().strip(),
            "chat_id": self.v_chat.get().strip(),
            "telegram_thread_id": format_telegram_thread_id(self.v_telegram_thread_id.get()),
            "caption_template": self.v_caption_template.get(),
            "split_large_files": bool(self.v_split_large_files.get()),
            "split_chunk_mb": clamp_split_chunk_mb(self.v_split_chunk_mb.get()),
            "telegram_enabled": self.v_telegram_enabled.get(),
            "drive_enabled": self.v_drive_enabled.get(),
            "drive_credentials": self.v_drive_credentials.get().strip(),
            "drive_folder_id": self.v_drive_folder_id.get().strip(),
            "drive_folder_name": self.v_drive_folder_name.get().strip() or "TelegramBackup",
            "drive_mirror_folders": bool(self.v_drive_mirror_folders.get()),
            "watch_folders": list(self.watch_folders),
            "paused_folders": sorted(self.paused_folders),
            "folder_destinations": dict(self.folder_destinations),
            "folder_ignore_patterns": dict(self.folder_ignore_patterns),
            "folder_threads": dict(self.folder_threads),
            "subfolders": self.v_sub.get(),
            "all_files": self.v_all_files.get(),
            "categories": [c for c, v in self.v_cats.items() if v.get()],
            "autostart": self.v_autostart.get(),
            "bg_mode": self.v_bg_mode.get(),
            "min_tray": self.v_min_tray.get(),
            "theme": self.theme_name.get(),
            "machine_id": get_machine_id(),
            "start_minimized": self.v_start_minimized.get(),
            "notifications": self.v_notifications.get(),
            "stability_enabled": self.v_stability_enabled.get(),
            "stability_delay": self._stability_delay(),
            "retry_count": safe_int(self.v_retry_count.get(), 5, 1),
            "retry_delay": safe_float(self.v_retry_delay.get(), 1.5, 0.0),
            "bandwidth_limit": self._current_limit(),
            "custom_bandwidth": self.v_custom_bandwidth.get().strip(),
            "daily_quota_mb": self._current_quota_mb(),
            "pause_when_offline": self.v_pause_offline.get(),
            "network_check_interval": safe_int(self.v_network_interval.get(), 30, 10),
            "queue_warning": safe_int(self.v_queue_warning.get(), 2500, 1),
            "smart_ignore": self.v_smart_ignore.get(),
            "ignore_patterns": parse_ignore_patterns(self.v_ignore_patterns.get()),
            "custom_extensions": parse_extensions(self.v_custom_exts.get()),
            "min_file_size_kb": safe_int(self.v_min_size_kb.get(), 0, 0),
            "max_file_size_mb": safe_int(self.v_max_size_mb.get(), 0, 0),
            "max_file_age_days": safe_int(self.v_max_age_days.get(), 0, 0),
            "watch_modified": self.v_watch_modified.get(),
            "quiet_hours_enabled": self.v_quiet_enabled.get(),
            "quiet_hours_start": self.v_quiet_start.get().strip() or "22:00",
            "quiet_hours_end": self.v_quiet_end.get().strip() or "07:00",
            "auto_rescan_minutes": parse_rescan_interval(self.v_auto_rescan_label.get()),
            "scan_on_startup": self.v_scan_on_startup.get(),
            "scheduled_scan_enabled": self.v_sched_scan_enabled.get(),
            "scheduled_scan_time": self.v_sched_scan_time.get().strip() or "21:00",
            "scheduled_scan_weekdays_only": self.v_sched_scan_weekdays.get(),
            "queue_priority": parse_queue_priority(self.v_queue_priority_label.get()),
            "auto_retry_failed_minutes": parse_auto_retry_minutes(self.v_auto_retry_label.get()),
            "upload_delay_seconds": parse_upload_delay_seconds(self.v_upload_delay_label.get()),
            "eco_mode_enabled": bool(self.v_eco_mode.get()),
            "eco_wake_interval_minutes": parse_eco_wake_minutes(self.v_eco_wake_label.get()),
            "eco_active_limit_minutes": parse_eco_active_minutes(self.v_eco_active_label.get()),
            "eco_power_throttle": bool(self.v_eco_power_throttle.get()),
            "power_guard_mode": parse_power_guard_mode(self.v_power_guard_label.get()),
            "daily_digest_enabled": bool(self.v_daily_digest_enabled.get()),
            "daily_digest_time": self.v_daily_digest_time.get().strip() or DAILY_DIGEST_DEFAULT_TIME,
            "daily_digest_weekdays_only": bool(self.v_daily_digest_weekdays.get()),
            "min_free_disk_mb": parse_min_free_disk_mb(self.v_min_free_disk_label.get()),
            "auto_check_updates": bool(self.v_auto_check_updates.get()),
            "skipped_update_version": str(self._skipped_update_version or ""),
        }

    def _save(self):
        rotate_config_snapshot(CONFIG_FILE)
        save_cfg(self._collect_config_dict())


def main():
    """Entry point — used by setup.py console_scripts."""
    args_low = [a.lower() for a in sys.argv[1:]]
    minimized_flag = "--minimized" in args_low
    post_update_flag = "--post-update" in args_low
    app = App(start_minimized_arg=minimized_flag, post_update_arg=post_update_flag)
    app.mainloop()


if __name__ == "__main__":
    main()
