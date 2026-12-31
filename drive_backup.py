"""Optional Google Drive backup support for TelegramBackup v5.

The module keeps Google dependencies optional so Telegram-only users can run the
application without configuring Google Drive. OAuth credentials and tokens stay
on the local Windows machine and are never written to the repository.

v5.0 improvements:
  - Fixed missing ``DriveUploader.on_speed`` callback initialization.
  - Adaptive resumable chunk sizing: 4 MB when unlimited, scaled down to
    multiples of 256 KB when a bandwidth cap is active.
  - Atomic debounced history writes to ``.tgbackup_v3_drive_history.json``
    (100% backward-compatible file path and JSON format).
"""

import json
import mimetypes
import os
import queue
import threading
import time
from pathlib import Path

from bandwidth import BandwidthLimiter, PriorityPathQueue

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
DRIVE_TOKEN_FILE = os.path.join(os.path.expanduser("~"), ".tgbackup_v3_drive_token.json")
DRIVE_HISTORY_FILE = os.path.join(os.path.expanduser("~"), ".tgbackup_v3_drive_history.json")

MIN_DRIVE_CHUNK = 256 * 1024        # 256 KB (Drive resumable upload quantum)
UNLIMITED_DRIVE_CHUNK = 4 * 1024 * 1024  # 4 MB when unlimited

_IMPORT_ERROR = None
try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload
except ImportError as exc:  # pragma: no cover - exercised on machines without extras
    _IMPORT_ERROR = exc


def drive_available():
    """Return whether the optional Google client libraries are installed."""
    return _IMPORT_ERROR is None


def drive_install_hint():
    return "Install Google Drive support with: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib"


def choose_drive_chunk_size(limiter=None) -> int:
    """Choose an optimal Drive resumable chunk size (multiple of 256 KB).

    Uses 4 MB when unlimited so large files saturate broadband connections with
    minimal HTTP round-trips; scales down smoothly when a bandwidth limit is set
    so the shared token bucket controls rate accurately.
    """
    limit = int(getattr(limiter, "limit", 0) or 0) if limiter is not None else 0
    if limit <= 0:
        return UNLIMITED_DRIVE_CHUNK
    units = max(1, min(UNLIMITED_DRIVE_CHUNK // MIN_DRIVE_CHUNK, limit // MIN_DRIVE_CHUNK))
    return units * MIN_DRIVE_CHUNK


def _atomic_write_json(path, payload, compact=False):
    """Write JSON atomically via temp file + fsync + os.replace."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            if compact:
                json.dump(payload, handle, separators=(",", ":"))
            else:
                json.dump(payload, handle, indent=2)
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


def _load_history(path=DRIVE_HISTORY_FILE):
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as handle:
                return set(json.load(handle))
    except Exception:
        pass
    return set()


def _save_history(values, path=DRIVE_HISTORY_FILE):
    _atomic_write_json(path, list(values), compact=True)


def compute_drive_relative_dirs(file_path, watch_folders=None) -> list[str]:
    """Compute [watch_root_name, *subdirs] for mirroring a local path in Google Drive."""
    if not file_path or not watch_folders:
        return []
    abs_file = os.path.abspath(str(file_path))
    parent_dir = os.path.dirname(abs_file)
    norm_parent = os.path.normcase(os.path.normpath(parent_dir))
    best_len = -1
    best_root = None
    for raw_root in watch_folders:
        if not raw_root:
            continue
        abs_root = os.path.abspath(str(raw_root))
        norm_root = os.path.normcase(os.path.normpath(abs_root))
        if norm_parent == norm_root or norm_parent.startswith(norm_root + os.sep):
            if len(norm_root) > best_len:
                best_len = len(norm_root)
                best_root = abs_root
    if best_root is None:
        return []
    root_name = os.path.basename(best_root.rstrip("\\/")) or "Backup"
    rel = os.path.relpath(parent_dir, best_root)
    parts = [root_name]
    if rel and rel != ".":
        parts.extend(p for p in Path(rel).parts if p and p not in {".", ".."})
    return parts


class GoogleDriveClient:
    """Small wrapper around Drive v3 using a local desktop OAuth flow."""

    def __init__(self, credentials_path, token_path=DRIVE_TOKEN_FILE):
        self.credentials_path = os.path.abspath(os.path.expanduser(credentials_path or ""))
        self.token_path = os.path.abspath(os.path.expanduser(token_path))
        self.service = None
        self._folder_cache = {}
        self._folder_lock = threading.Lock()

    def authenticate(self):
        if not drive_available():
            raise RuntimeError(drive_install_hint())
        if not self.credentials_path or not os.path.isfile(self.credentials_path):
            raise FileNotFoundError("Select the Google OAuth desktop credentials JSON file first.")

        creds = None
        if os.path.isfile(self.token_path):
            try:
                creds = Credentials.from_authorized_user_file(self.token_path, [DRIVE_SCOPE])
            except Exception:
                creds = None

        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        elif not creds or not creds.valid:
            flow = InstalledAppFlow.from_client_secrets_file(self.credentials_path, [DRIVE_SCOPE])
            creds = flow.run_local_server(port=0, open_browser=True)

        token_dir = os.path.dirname(self.token_path)
        if token_dir:
            os.makedirs(token_dir, exist_ok=True)
        tmp_token = f"{self.token_path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp_token, "w", encoding="utf-8") as handle:
            handle.write(creds.to_json())
            handle.flush()
        os.replace(tmp_token, self.token_path)

        self.service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return self.service

    def ensure_service(self):
        return self.service or self.authenticate()

    def test_connection(self):
        service = self.ensure_service()
        # A minimal Drive v3 request that works with the drive.file scope.
        result = service.files().list(
            pageSize=1,
            spaces="drive",
            q="trashed = false",
            fields="files(id,name)",
        ).execute()
        return result.get("files", [])

    def create_folder(self, name="TelegramBackup", parent_id=""):
        service = self.ensure_service()
        metadata = {
            "name": name.strip() or "TelegramBackup",
            "mimeType": "application/vnd.google-apps.folder",
        }
        if parent_id.strip():
            metadata["parents"] = [parent_id.strip()]
        return service.files().create(body=metadata, fields="id,name").execute()

    def ensure_folder_path(self, folder_parts, root_folder_id="", cancel_event=None) -> str:
        """Find or create nested Drive folders under ``root_folder_id`` with thread-safe caching."""
        parent_id = (root_folder_id or "").strip()
        parts = [str(p).strip() for p in (folder_parts or ()) if str(p).strip()]
        if not parts:
            return parent_id
        service = self.ensure_service()
        for name in parts:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Upload paused or stopped")
            cache_key = (parent_id, name)
            with self._folder_lock:
                cached = self._folder_cache.get(cache_key)
            if cached:
                parent_id = cached
                continue
            escaped = name.replace("\\", "\\\\").replace("'", "\\'")
            parent_clause = f"'{parent_id}' in parents" if parent_id else "'root' in parents"
            query = (
                f"name = '{escaped}' and "
                "mimeType = 'application/vnd.google-apps.folder' and "
                f"{parent_clause} and trashed = false"
            )
            found = service.files().list(
                pageSize=1,
                spaces="drive",
                q=query,
                fields="files(id,name)",
            ).execute()
            files = found.get("files", [])
            if files:
                folder_id = files[0]["id"]
            else:
                created = self.create_folder(name=name, parent_id=parent_id)
                folder_id = created["id"]
            with self._folder_lock:
                self._folder_cache[cache_key] = folder_id
            parent_id = folder_id
        return parent_id

    def upload_file(self, file_path, folder_id="", progress_cb=None,
                    limiter=None, cancel_event=None, speed_cb=None,
                    relative_dirs=None):
        service = self.ensure_service()
        path = Path(file_path)
        target_folder_id = (folder_id or "").strip()
        if relative_dirs:
            target_folder_id = self.ensure_folder_path(
                relative_dirs,
                root_folder_id=target_folder_id,
                cancel_event=cancel_event,
            )
        metadata = {"name": path.name}
        if target_folder_id:
            metadata["parents"] = [target_folder_id]
        mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        chunksize = choose_drive_chunk_size(limiter)
        media = MediaFileUpload(
            str(path),
            mimetype=mime_type,
            resumable=True,
            chunksize=chunksize,
        )
        request = service.files().create(
            body=metadata,
            media_body=media,
            fields="id,name,size",
        )
        response = None
        last_bytes = 0
        last_time = time.monotonic()
        total_size = max(1, path.stat().st_size)
        while response is None:
            sent_before = int(getattr(media, "_progress", 0) or 0)
            planned = min(chunksize, max(0, total_size - sent_before))
            if limiter and planned and not limiter.acquire(planned, cancel_event):
                raise RuntimeError("Upload paused or stopped")
            status, response = request.next_chunk()
            if status is not None:
                progress = status.progress()
                if progress_cb:
                    progress_cb(progress)
                now = time.monotonic()
                current_bytes = int(progress * total_size)
                if speed_cb and now > last_time:
                    speed_cb(max(0, current_bytes - last_bytes) / (now - last_time))
                last_bytes, last_time = current_bytes, now
        if progress_cb:
            progress_cb(1.0)
        now = time.monotonic()
        if speed_cb and now > last_time and total_size > last_bytes:
            speed_cb((total_size - last_bytes) / max(0.05, now - last_time))
        return response


class DriveUploader(threading.Thread):
    """Background queue that uploads new files to Google Drive."""

    HISTORY_DEBOUNCE_SECONDS = 45.0

    def __init__(self, client, folder_id, callbacks, limiter=None, cancel_event=None,
                 history_path=DRIVE_HISTORY_FILE, priority_mode="fifo",
                 mirror_folders=False, watch_folders=None):
        super().__init__(daemon=True)
        self.client = client
        self.folder_id = (folder_id or "").strip()
        self.mirror_folders = bool(mirror_folders)
        self.watch_folders = list(watch_folders or [])
        self.on_log = callbacks["log"]
        self.on_stat = callbacks["stat"]
        self.on_success = callbacks["success"]
        self.on_skip = callbacks["skip"]
        self.on_speed = callbacks.get("speed", lambda *args, **kwargs: None)
        self.on_item = callbacks.get("item", lambda *args, **kwargs: None)
        self.is_cancelled = callbacks.get("is_cancelled", lambda path: False)
        self.is_online = callbacks.get("is_online", lambda: True)
        self.limiter = limiter or BandwidthLimiter()
        self.cancel_event = cancel_event or threading.Event()
        self.queue = PriorityPathQueue(mode=priority_mode)
        self.history_path = history_path
        self.uploaded = _load_history(self.history_path)
        self._history_lock = threading.Lock()
        self._history_dirty = False
        self._last_history_flush = time.monotonic()
        self.active = True
        self.max_retries = 4

    def _emit_item(self, path, destination, status, progress=0.0, retries=0, detail=""):
        try:
            self.on_item(path, destination, status, progress, retries, detail)
        except TypeError:
            self.on_item(path, destination, status, progress, retries)

    def set_priority_mode(self, mode: str) -> str:
        return self.queue.set_mode(mode)

    def promote(self, path: str) -> bool:
        return self.queue.promote(path)

    def enqueue(self, path, priority: bool = False):
        detail = "Prioritized for Google Drive" if priority else "Queued for Google Drive"
        self._emit_item(path, "Google Drive", "Waiting", 0.0, 0, detail)
        self.queue.put(path, priority=priority)

    def _flush_history(self, force=False):
        with self._history_lock:
            if not self._history_dirty:
                return
            now = time.monotonic()
            if not force and (now - self._last_history_flush) < self.HISTORY_DEBOUNCE_SECONDS:
                return
            snapshot = set(self.uploaded)
            self._history_dirty = False
            self._last_history_flush = now
        try:
            _save_history(snapshot, self.history_path)
        except OSError:
            with self._history_lock:
                self._history_dirty = True

    def stop(self):
        self.active = False
        self.cancel_event.set()
        self.limiter.set_paused(False)
        self._flush_history(force=True)

    def run(self):
        try:
            self.client.ensure_service()
            self.on_log("☁  Google Drive connected.", "done")
        except Exception as exc:
            self.on_log(f"❌  Google Drive connection failed: {exc}", "err")
            self.active = False
            return

        try:
            while self.active:
                try:
                    path = self.queue.get(timeout=1.5)
                except queue.Empty:
                    self._flush_history(force=False)
                    continue
                if self.is_cancelled(path):
                    self._emit_item(path, "Google Drive", "Removed", 0.0, 0, "Removed from queue")
                    continue
                if not os.path.exists(path):
                    self.on_log(f"⚠  Drive source gone: {os.path.basename(path)}", "warn")
                    self._emit_item(path, "Google Drive", "Error", 0.0, 0, "Source file no longer exists")
                    self.on_skip("error")
                    continue
                try:
                    size = os.path.getsize(path)
                    if size == 0:
                        self.on_log(f"⚠  Drive skipped empty file: {os.path.basename(path)}", "warn")
                        self._emit_item(path, "Google Drive", "Error", 0.0, 0, "Empty file (0 B)")
                        self.on_skip("error")
                        continue
                    key = f"{path}::{os.path.getmtime(path)}::{size}"
                    if key in self.uploaded:
                        self.on_log(f"⏭  Drive duplicate: {os.path.basename(path)}", "sub")
                        self._emit_item(path, "Google Drive", "Duplicate", 1.0, 0, "Already backed up to Google Drive")
                        self.on_skip("dup")
                        continue

                    self._emit_item(path, "Google Drive", "Uploading", 0.0, 0, "Starting Google Drive upload")
                    while self.active and not self.is_online():
                        self._emit_item(path, "Google Drive", "Paused", 0.0, 0, "Waiting for internet connection")
                        self.on_stat("Offline — waiting for internet connection")
                        time.sleep(5)
                    if not self.active:
                        break
                    self.on_stat(f"Drive: {os.path.basename(path)}…")
                    success = False
                    last_error = ""
                    for attempt in range(1, self.max_retries + 1):
                        if not self.active:
                            break
                        try:
                            self._emit_item(path, "Google Drive", "Uploading", 0.0, attempt - 1, f"Attempt {attempt}/{self.max_retries}")
                            rel_dirs = (
                                compute_drive_relative_dirs(path, self.watch_folders)
                                if self.mirror_folders
                                else None
                            )
                            self.client.upload_file(
                                path,
                                self.folder_id,
                                progress_cb=lambda pct, p=path, a=attempt: (
                                    self.on_stat(f"Drive {pct * 100:.0f}%: {os.path.basename(p)}"),
                                    self._emit_item(p, "Google Drive", "Uploading", pct, a - 1, f"Uploading ({pct * 100:.0f}%)"),
                                ),
                                limiter=self.limiter,
                                cancel_event=self.cancel_event,
                                speed_cb=self.on_speed,
                                relative_dirs=rel_dirs,
                            )
                            with self._history_lock:
                                self.uploaded.add(key)
                                self._history_dirty = True
                            self._flush_history(force=False)
                            self.on_log(f"☁  ✅  {os.path.basename(path)}", "done")
                            self.on_success(1)
                            self._emit_item(path, "Google Drive", "Completed", 1.0, attempt - 1, "Uploaded to Google Drive")
                            success = True
                            break
                        except Exception as exc:
                            last_error = str(exc)
                            if attempt >= self.max_retries:
                                self.on_log(
                                    f"❌  Drive upload failed: {os.path.basename(path)} — {exc}",
                                    "err",
                                )
                            else:
                                self.on_log(
                                    f"⚠  Drive retry {attempt}/{self.max_retries}: {exc}",
                                    "warn",
                                )
                                self._emit_item(path, "Google Drive", "Retrying", 0.0, attempt, f"Retry {attempt}/{self.max_retries}: {last_error}")
                                time.sleep(2 ** attempt)
                    if not success and self.active:
                        self._emit_item(path, "Google Drive", "Error", 0.0, self.max_retries, last_error or "Drive upload failed")
                        self.on_skip("error")
                    self.on_stat("Watching…")
                except Exception as exc:
                    self.on_log(f"❌  Drive worker error: {exc}", "err")
                    self.on_skip("error")
        finally:
            self._flush_history(force=True)


__all__ = [
    "DRIVE_TOKEN_FILE",
    "DRIVE_HISTORY_FILE",
    "MIN_DRIVE_CHUNK",
    "UNLIMITED_DRIVE_CHUNK",
    "choose_drive_chunk_size",
    "compute_drive_relative_dirs",
    "GoogleDriveClient",
    "DriveUploader",
    "drive_available",
    "drive_install_hint",
]
