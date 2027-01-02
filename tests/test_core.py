import csv
import io
import json
import os
import sys
import tempfile
import threading
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bandwidth import BandwidthLimiter, PriorityPathQueue, ThrottledReader, normalize_priority_mode
from drive_backup import (
    MIN_DRIVE_CHUNK,
    UNLIMITED_DRIVE_CHUNK,
    DriveUploader,
    GoogleDriveClient,
    _load_history as _load_drive_history,
    _save_history as _save_drive_history,
    choose_drive_chunk_size,
    compute_drive_relative_dirs,
)
from telegram import InputFile
from updater import (
    apply_source_zip_update,
    backup_user_settings,
    build_windows_exe_swap_ps1,
    build_windows_exe_swap_script,
    cleanup_old_exe_backup,
    compute_file_sha256,
    consume_update_receipt,
    is_allowed_source_relpath,
    is_newer_version,
    launch_windows_exe_swap,
    parse_release_payload,
    parse_sha256sums,
    parse_version_tuple,
    verify_file_sha256,
    write_update_receipt,
)
from telegram_backup_v3 import (
    CAPTION_PRESETS,
    DAILY_DIGEST_DEFAULT_TIME,
    DEFAULT_ECO_ACTIVE_LIMIT_MINUTES,
    DEFAULT_ECO_WAKE_MINUTES,
    DEFAULT_MIN_FREE_DISK_MB,
    DEFAULT_UPLOAD_DELAY_SECONDS,
    IGNORE_PRESETS,
    MIN_FREE_DISK_CHOICES,
    POWER_GUARD_CHOICES,
    UPLOAD_DELAY_CHOICES,
    VERSION,
    FileFilter,
    FolderWatcher,
    HistoryStore,
    StatsManager,
    Uploader,
    analyze_storage_footprint,
    annotate_history_existence,
    build_telegram_caption,
    build_telegram_digest_message,
    classify_file_category,
    clamp_split_chunk_mb,
    cleanup_split_parts,
    cleanup_stale_archives,
    cleanup_stale_history_tmps,
    cleanup_stale_splits,
    clear_upload_history,
    collect_pending_files,
    collect_retryable_failed_items,
    compute_folder_coverage,
    count_files,
    create_folder_archive,
    create_recovery_bundle,
    detect_modified_files,
    discover_split_parts,
    estimate_eta,
    evaluate_backup_readiness,
    evaluate_daily_quota,
    evaluate_disk_space_guard,
    evaluate_eco_cycle_state,
    evaluate_power_guard,
    evaluate_snooze_state,
    export_config_file,
    export_backup_report_html,
    export_backup_report_md,
    export_duplicates_csv,
    export_footprint_csv,
    export_modified_csv,
    export_queue_csv,
    export_stats_csv,
    extract_history_paths,
    extract_latest_history_index,
    extract_prunable_dir_names,
    fhash,
    filter_command_palette_entries,
    filter_history_records,
    filter_modified_files,
    filter_pending_files,
    filter_queue_items,
    filter_recent_transfers,
    filter_watch_folders,
    find_missing_history_keys,
    format_data_quota,
    format_diagnostics_report,
    format_eco_active_limit,
    format_eco_countdown,
    format_eco_wake_interval,
    format_folder_dest_label,
    format_limit,
    format_auto_retry_interval,
    format_max_age_days,
    format_min_free_disk_mb,
    format_power_guard_mode,
    format_queue_priority,
    format_queue_progress_cell,
    format_rescan_interval,
    format_snooze_remaining,
    format_telegram_thread_id,
    format_upload_delay,
    format_upload_delay_compact,
    generate_backup_audit_report,
    get_disk_free_mb,
    get_process_memory_mb,
    get_windows_power_status,
    import_config_file,
    inspect_recovery_bundle,
    is_in_quiet_hours,
    iter_files_scandir,
    list_config_snapshots,
    load_history_records,
    match_folder_dest_mode,
    matches_ignore_patterns,
    merge_ignore_patterns,
    normalize_folder_dest_mode,
    parse_data_quota,
    parse_eco_active_minutes,
    parse_eco_wake_minutes,
    parse_extensions,
    parse_history_record,
    parse_limit,
    parse_auto_retry_minutes,
    parse_max_age_days,
    parse_min_free_disk_mb,
    parse_power_guard_mode,
    parse_queue_priority,
    parse_rescan_interval,
    parse_snooze_minutes,
    parse_telegram_thread_id,
    parse_upload_delay_seconds,
    preview_backup_scan,
    reassemble_split_parts,
    redact_config_secrets,
    remove_history_keys,
    resolve_folder_filter,
    resolve_folder_route,
    resolve_folder_thread,
    rotate_config_snapshot,
    scan_duplicate_files,
    should_auto_retry_failed,
    should_run_auto_rescan,
    should_run_scheduled_scan,
    should_send_daily_digest,
    sort_queue_items,
    sort_watch_folders,
    split_file_into_chunks,
    summarize_queue_items,
    trim_process_memory,
    truncate_middle,
)


class Sink:
    def __init__(self):
        self.items = []
        self.event = threading.Event()

    def enqueue(self, path):
        self.items.append(path)
        self.event.set()


def test_bandwidth_and_streaming_progress():
    assert parse_limit("500 KB/s") == 500 * 1024
    assert parse_limit("2 MB/s") == 2 * 1024 * 1024
    assert format_limit(0) == "Unlimited"

    payload = b"x" * (600 * 1024)
    progress_events = []
    speed_events = []
    with tempfile.NamedTemporaryFile(delete=False) as handle:
        handle.write(payload)
        path = handle.name
    try:
        limiter = BandwidthLimiter(0)
        with open(path, "rb") as raw:
            reader = ThrottledReader(
                raw,
                limiter,
                threading.Event(),
                total_size=len(payload),
                progress_cb=progress_events.append,
                speed_cb=speed_events.append,
                report_interval=0.05,
            )
            chunks = []
            while True:
                data = reader.read(128 * 1024)
                if not data:
                    break
                chunks.append(data)
            assert b"".join(chunks) == payload
            assert reader.bytes_read == len(payload)
            assert progress_events and progress_events[-1] == 1.0
            assert speed_events

        stream = ThrottledReader(
            io.BytesIO(b"abc"),
            BandwidthLimiter(128 * 1024),
            threading.Event(),
            total_size=3,
        )
        upload_file = InputFile(stream, filename="sample.bin", read_file_handle=False)
        assert upload_file.filename == "sample.bin"
    finally:
        os.unlink(path)


def test_drive_uploader_on_speed_fix_and_adaptive_chunks():
    # Adaptive chunks: 4 MB unlimited, 256 KB minimum, multiples of 256 KB when capped
    assert choose_drive_chunk_size(None) == UNLIMITED_DRIVE_CHUNK
    assert choose_drive_chunk_size(BandwidthLimiter(0)) == UNLIMITED_DRIVE_CHUNK
    assert choose_drive_chunk_size(BandwidthLimiter(128 * 1024)) == MIN_DRIVE_CHUNK
    assert choose_drive_chunk_size(BandwidthLimiter(1024 * 1024)) == 1024 * 1024
    assert choose_drive_chunk_size(BandwidthLimiter(10 * 1024 * 1024)) == UNLIMITED_DRIVE_CHUNK

    # Verify DriveUploader initializes on_speed safely even when omitted from callbacks
    with tempfile.TemporaryDirectory() as tmp:
        hist_path = os.path.join(tmp, "drive_hist.json")
        base_cbs = {
            "log": lambda *a, **k: None,
            "stat": lambda *a, **k: None,
            "success": lambda *a, **k: None,
            "skip": lambda *a, **k: None,
        }
        du_default = DriveUploader(None, "", base_cbs, history_path=hist_path)
        assert callable(du_default.on_speed)
        du_default.on_speed(12345.0)  # must not raise

        seen = []
        du_custom = DriveUploader(None, "", {**base_cbs, "speed": seen.append}, history_path=hist_path)
        du_custom.on_speed(42.0)
        assert seen == [42.0]


def test_smart_ignore_size_and_watcher_events():
    # Smart Ignore defaults
    assert matches_ignore_patterns(r"C:\docs\~$Budget.xlsx", smart_ignore=True)
    assert matches_ignore_patterns("download.tmp", smart_ignore=True)
    assert matches_ignore_patterns("video.part", smart_ignore=True)
    assert matches_ignore_patterns("installer.crdownload", smart_ignore=True)
    assert matches_ignore_patterns("Thumbs.db", smart_ignore=True)
    assert not matches_ignore_patterns("report.pdf", smart_ignore=True)

    # Custom patterns
    assert matches_ignore_patterns("debug.log", smart_ignore=False, custom_patterns=["*.log", "*.bak"])
    assert not matches_ignore_patterns("notes.txt", smart_ignore=False, custom_patterns=["*.log", "*.bak"])

    sink = Sink()
    with tempfile.TemporaryDirectory() as folder:
        f_filter = FileFilter(
            exts=[],
            smart_ignore=True,
            ignore_patterns=["*.log"],
            min_size_bytes=5,
            max_size_bytes=1024,
        )
        watcher = FolderWatcher(
            [sink], [], lambda *_: None,
            stability_enabled=True, stability_delay=0.2,
            file_filter=f_filter, watch_modified=True,
        )

        # Ignored temp file should not enqueue
        tmp_f = Path(folder) / "~$lock.docx"
        tmp_f.write_bytes(b"0123456789")
        watcher.on_created(type("E", (), {"is_directory": False, "src_path": str(tmp_f)})())

        # Too small file (<5 bytes) should be skipped after stability
        tiny = Path(folder) / "tiny.txt"
        tiny.write_bytes(b"hi")
        watcher.on_created(type("E", (), {"is_directory": False, "src_path": str(tiny)})())

        # Normal growing file should enqueue once stable
        growing = Path(folder) / "growing.bin"
        growing.write_bytes(b"first")
        watcher.on_created(type("E", (), {"is_directory": False, "src_path": str(growing)})())
        time.sleep(0.1)
        with growing.open("ab") as handle:
            handle.write(b"second")
        assert sink.event.wait(2.5)
        assert str(growing) in sink.items
        assert str(tmp_f) not in sink.items
        assert str(tiny) not in sink.items

        # Atomic save (on_moved) from .tmp -> .docx should enqueue dest_path
        sink.event.clear()
        final_doc = Path(folder) / "final.docx"
        final_doc.write_bytes(b"hello world")
        watcher.on_moved(type("E", (), {
            "is_directory": False,
            "src_path": str(Path(folder) / "save.tmp"),
            "dest_path": str(final_doc),
        })())
        assert sink.event.wait(2.5)
        assert str(final_doc) in sink.items

        # Optional on_modified should enqueue
        sink.event.clear()
        edited = Path(folder) / "edited.txt"
        edited.write_bytes(b"v2 content")
        watcher.on_modified(type("E", (), {"is_directory": False, "src_path": str(edited)})())
        assert sink.event.wait(2.5)
        assert str(edited) in sink.items


def test_scandir_and_atomic_debounced_history():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "tree"
        (root / "sub").mkdir(parents=True)
        (root / "a.txt").write_text("a", encoding="utf-8")
        (root / "sub" / "b.txt").write_text("b", encoding="utf-8")
        assert count_files(str(root), recursive=False) == 1
        assert count_files(str(root), recursive=True) == 2
        assert len(list(iter_files_scandir(str(root), recursive=True))) == 2

        hist_file = Path(tmp) / ".tgbackup_v3_history.json"
        store = HistoryStore(str(hist_file), debounce_seconds=60.0)
        store.add("file1::abc")
        # Not yet flushed due to debounce
        assert not hist_file.exists()
        assert "file1::abc" in store
        # Forced flush writes atomically
        assert store.flush(force=True)
        assert hist_file.exists()
        loaded = json.loads(hist_file.read_text(encoding="utf-8"))
        assert loaded == ["file1::abc"]


def test_html_caption_quiet_hours_csv_and_config_io():
    cap = build_telegram_caption("Q&A <2026>_final*.pdf", 2048, machine_id="PC01", version="v5.0", author="Made by 3ala")
    assert "&lt;2026&gt;" in cap
    assert "Q&amp;A" in cap
    assert "<b>TelegramBackup v5.0</b>" in cap
    assert "<code>Q&amp;A &lt;2026&gt;_final*.pdf</code>" in cap

    # Overnight quiet hours 22:00 -> 07:00
    assert is_in_quiet_hours("22:00", "07:00", datetime(2026, 12, 9, 23, 30))
    assert is_in_quiet_hours("22:00", "07:00", datetime(2026, 12, 9, 6, 59))
    assert not is_in_quiet_hours("22:00", "07:00", datetime(2026, 12, 9, 7, 0))
    assert not is_in_quiet_hours("22:00", "07:00", datetime(2026, 12, 9, 14, 0))
    # Daytime quiet hours 09:00 -> 17:00
    assert is_in_quiet_hours("09:00", "17:00", datetime(2026, 12, 9, 12, 0))
    assert not is_in_quiet_hours("09:00", "17:00", datetime(2026, 12, 9, 18, 0))

    with tempfile.TemporaryDirectory() as tmp:
        # Stats CSV export
        stats = StatsManager(os.path.join(tmp, "stats.json"))
        stats.record_upload(4096)
        stats.record_skip()
        csv_path = os.path.join(tmp, "stats.csv")
        export_stats_csv(stats.snapshot(), csv_path, avg_speed="512 KB/s", peak_speed="1.2 MB/s")
        with open(csv_path, encoding="utf-8") as f:
            rows = list(csv.reader(f))
        assert len(rows) == 4
        assert rows[1][0] == "Today" and rows[1][2] == "1" and rows[1][3] == "4096"

        # Config export / import round-trip
        cfg_path = os.path.join(tmp, "exported.json")
        sample_cfg = {"theme": "light", "smart_ignore": True, "quiet_hours_start": "23:00"}
        export_config_file(sample_cfg, cfg_path)
        assert import_config_file(cfg_path) == sample_cfg


def test_v51_eta_queue_filter_and_history_reset():
    assert estimate_eta(0, 1000) == ""
    assert estimate_eta(1000, 0) == ""
    assert estimate_eta(200, 1000) == "<1s left"
    assert estimate_eta(15000, 1000) == "~15s left"
    assert estimate_eta(125000, 1000) == "~2m 05s left"
    assert estimate_eta(3660000, 1000) == "~1h 01m left"

    items = {
        "Telegram::C:/a/report.pdf": {"path": "C:/a/report.pdf", "source": "C:/a", "destination": "Telegram", "status": "Uploading"},
        "Telegram::C:/a/photo.jpg": {"path": "C:/a/photo.jpg", "source": "C:/a", "destination": "Telegram", "status": "Completed"},
        "Google Drive::C:/b/vid.mp4": {"path": "C:/b/vid.mp4", "source": "C:/b", "destination": "Google Drive", "status": "Error"},
        "Telegram::C:/b/dup.txt": {"path": "C:/b/dup.txt", "source": "C:/b", "destination": "Telegram", "status": "Duplicate"},
    }
    order = list(items.keys())
    assert len(filter_queue_items(items, order, "", "All")) == 4
    assert [k for k, _ in filter_queue_items(items, order, "", "Active")] == ["Telegram::C:/a/report.pdf"]
    assert [k for k, _ in filter_queue_items(items, order, "", "Errors")] == ["Google Drive::C:/b/vid.mp4"]
    assert [k for k, _ in filter_queue_items(items, order, "", "Skipped")] == ["Telegram::C:/b/dup.txt"]
    assert [k for k, _ in filter_queue_items(items, order, "drive", "All")] == ["Google Drive::C:/b/vid.mp4"]
    assert [k for k, _ in filter_queue_items(items, order, "photo", "Completed")] == ["Telegram::C:/a/photo.jpg"]

    with tempfile.TemporaryDirectory() as tmp:
        hist = os.path.join(tmp, ".tgbackup_v3_history.json")
        Path(hist).write_text(json.dumps(["k1", "k2", "k3"]), encoding="utf-8")
        assert clear_upload_history(hist) == 3
        assert json.loads(Path(hist).read_text(encoding="utf-8")) == []


def test_v52_dry_run_preview_filter_explain_and_auto_rescan():
    assert VERSION.startswith("v5.")

    # FileFilter.explain
    ff = FileFilter(
        exts=[".pdf", ".txt"],
        smart_ignore=True,
        ignore_patterns=["*.bak", "build/*"],
        min_size_bytes=5,
        max_size_bytes=1024,
    )
    ok_empty, msg_empty = ff.explain("")
    assert not ok_empty and "Enter" in msg_empty
    ok_ign, msg_ign = ff.explain("~$report.pdf")
    assert not ok_ign and "Smart Ignore" in msg_ign
    ok_pat, _ = ff.explain("build/notes.txt")
    assert not ok_pat
    ok_ext, msg_ext = ff.explain("photo.png")
    assert not ok_ext and ".png" in msg_ext
    ok_good, msg_good = ff.explain("report.pdf")
    assert ok_good and "Included" in msg_good

    # Auto-rescan interval parsing & scheduling logic
    assert format_rescan_interval(0) == "Off"
    assert format_rescan_interval(15) == "15 min"
    assert format_rescan_interval(60) == "1 hour"
    assert format_rescan_interval(360) == "6 hours"
    assert parse_rescan_interval("Off") == 0
    assert parse_rescan_interval("30 min") == 30
    assert parse_rescan_interval("1 hour") == 60
    assert parse_rescan_interval("6 hours") == 360
    assert parse_rescan_interval(45) == 45

    assert not should_run_auto_rescan(False, False, False, 15, 0.0, 2000.0)
    assert not should_run_auto_rescan(True, True, False, 15, 0.0, 2000.0)
    assert not should_run_auto_rescan(True, False, True, 15, 0.0, 2000.0)
    assert not should_run_auto_rescan(True, False, False, 0, 0.0, 2000.0)
    assert not should_run_auto_rescan(True, False, False, 15, 100.0, 900.0)
    assert should_run_auto_rescan(True, False, False, 15, 100.0, 1000.0)

    # Dry-run preview scan
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "docs"
        root.mkdir()
        keep_pdf = root / "report.pdf"
        keep_pdf.write_bytes(b"hello world")
        dup_txt = root / "already.txt"
        dup_txt.write_bytes(b"backed up")
        ignored_tmp = root / "temp.tmp"
        ignored_tmp.write_bytes(b"123456")
        tiny_txt = root / "tiny.txt"
        tiny_txt.write_bytes(b"hi")
        wrong_ext = root / "pic.png"
        wrong_ext.write_bytes(b"1234567890")

        tg_hist = {f"{dup_txt}::{fhash(str(dup_txt))}"}
        summary = preview_backup_scan(
            [str(root)],
            ff,
            recursive=True,
            tg_history=tg_hist,
            tg_enabled=True,
            drive_enabled=False,
        )
        assert summary["total_files"] == 5
        assert summary["eligible_files"] == 1
        assert summary["eligible_bytes"] == len(b"hello world")
        assert summary["duplicate_files"] == 1
        assert summary["filtered_out"] == 3
        assert summary["filtered_reasons"]["ignored"] == 1
        assert summary["filtered_reasons"]["ext"] == 1
        assert summary["filtered_reasons"]["min_size"] == 1
        assert len(summary["sample_eligible"]) == 1
        assert summary["sample_eligible"][0]["name"] == "report.pdf"


def test_v53_category_analytics_queue_sort_and_diagnostics():
    assert VERSION.startswith("v5.")

    # File category classification
    assert classify_file_category("Q4_Report.PDF") == "Documents"
    assert classify_file_category(r"C:\pics\holiday.png") == "Images"
    assert classify_file_category("clip.mp4") == "Videos"
    assert classify_file_category("archive.zip") == "Archives"
    assert classify_file_category("main.py") == "Code"
    assert classify_file_category("Makefile") == "Other"
    assert classify_file_category("weird.xyz123") == "Other"

    # Backward-compatible StatsManager migration + category & 7-day analytics
    with tempfile.TemporaryDirectory() as tmp:
        stats_path = os.path.join(tmp, ".tgbackup_v4_stats.json")
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        legacy_payload = {
            "date": yesterday,
            "today": {"uploaded": 3, "bytes": 3000, "errors": 1, "skipped": 0},
            "all_time": {"uploaded": 10, "bytes": 10000, "errors": 1, "skipped": 2},
        }
        Path(stats_path).write_text(json.dumps(legacy_payload), encoding="utf-8")

        sm = StatsManager(stats_path)
        sm.record_upload(1024, filename="report.pdf")
        sm.record_upload(2048, filename="photo.jpg")
        sm.record_upload(512)  # filename omitted -> still backward-compatible
        sm.record_error()
        sm.record_skip()
        sm.flush()

        series = sm.daily_series(7)
        assert len(series) == 7
        assert series[-2]["date"] == yesterday and series[-2]["uploaded"] == 3
        assert series[-1]["date"] == date.today().isoformat()
        assert series[-1]["uploaded"] == 3
        assert series[-1]["bytes"] == 3584
        assert series[-1]["errors"] == 1
        assert series[-1]["skipped"] == 1

        breakdown = sm.category_breakdown()
        assert len(breakdown) == 2
        assert breakdown[0]["category"] == "Images"
        assert breakdown[0]["bytes"] == 2048
        assert breakdown[1]["category"] == "Documents"
        assert breakdown[1]["bytes"] == 1024
        assert abs(breakdown[0]["share"] + breakdown[1]["share"] - 1.0) < 1e-6

    # Queue sorting & summary helpers
    q_items = {
        "Telegram::C:/a/z.pdf": {"path": "C:/a/z.pdf", "size": 200, "source": "C:/a", "destination": "Telegram", "status": "Completed", "progress": 1.0, "retries": 0},
        "Google Drive::C:/b/a.zip": {"path": "C:/b/a.zip", "size": 5000, "source": "C:/b", "destination": "Google Drive", "status": "Uploading", "progress": 0.4, "retries": 1},
        "Telegram::C:/b/m.txt": {"path": "C:/b/m.txt", "size": 50, "source": "C:/b", "destination": "Telegram", "status": "Error", "progress": 0.0, "retries": 5},
    }
    pairs = list(q_items.items())
    by_file = sort_queue_items(pairs, "file", descending=False)
    assert [os.path.basename(p[1]["path"]) for p in by_file] == ["a.zip", "m.txt", "z.pdf"]
    by_size_desc = sort_queue_items(pairs, "size", descending=True)
    assert [p[1]["size"] for p in by_size_desc] == [5000, 200, 50]
    assert sort_queue_items(pairs, "", False) == pairs

    summary = summarize_queue_items(q_items)
    assert summary["total"] == 3
    assert summary["pending"] == 1
    assert summary["pending_bytes"] == 5000
    assert summary["completed"] == 1
    assert summary["errors"] == 1

    # DriveUploader compatibility with both 5-arg and 6-arg item callbacks
    with tempfile.TemporaryDirectory() as tmp:
        hist_path = os.path.join(tmp, "drive_hist.json")
        five_arg_calls = []
        du5 = DriveUploader(
            None, "",
            {
                "log": lambda *a, **k: None,
                "stat": lambda *a, **k: None,
                "success": lambda *a, **k: None,
                "skip": lambda *a, **k: None,
                "item": lambda path, dest, status, prog, retries: five_arg_calls.append((path, dest, status)),
            },
            history_path=hist_path,
        )
        du5.enqueue("C:/tmp/file.txt")
        assert five_arg_calls == [("C:/tmp/file.txt", "Google Drive", "Waiting")]

        six_arg_calls = []
        du6 = DriveUploader(
            None, "",
            {
                "log": lambda *a, **k: None,
                "stat": lambda *a, **k: None,
                "success": lambda *a, **k: None,
                "skip": lambda *a, **k: None,
                "item": lambda path, dest, status, prog, retries, detail="": six_arg_calls.append((status, detail)),
            },
            history_path=hist_path,
        )
        du6.enqueue("C:/tmp/file.txt")
        assert six_arg_calls == [("Waiting", "Queued for Google Drive")]


def test_v54_ignore_presets_dir_pruning_history_inspector_and_queue_csv():
    assert VERSION.startswith("v5.")

    # Merge ignore presets without case-insensitive duplicates
    merged = merge_ignore_patterns("*.log, node_modules/*", IGNORE_PRESETS["Dev Artifacts"])
    assert merged.count("*.log") == 1
    assert merged.count("node_modules/*") == 1
    assert ".git/*" in merged
    assert "__pycache__/*" in merged

    prunable = extract_prunable_dir_names(["node_modules/*", "*/.git/*", "src/build/*", "*.log"])
    assert "node_modules" in prunable
    assert ".git" in prunable
    assert "build" not in prunable

    # Directory pruning during os.scandir(), count_files(), and preview_backup_scan()
    ff = FileFilter(exts=[], smart_ignore=True, ignore_patterns=IGNORE_PRESETS["Dev Artifacts"])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "project"
        (root / "src").mkdir(parents=True)
        (root / "node_modules" / "pkg").mkdir(parents=True)
        (root / ".git" / "objects").mkdir(parents=True)
        (root / "src" / "app.py").write_text("print('ok')", encoding="utf-8")
        (root / "node_modules" / "pkg" / "index.js").write_text("module.exports={}", encoding="utf-8")
        (root / ".git" / "objects" / "abc").write_bytes(b"1234")

        assert not ff.should_descend(str(root / "node_modules"))
        assert not ff.should_descend(str(root / ".git"))
        assert ff.should_descend(str(root / "src"))

        found = list(iter_files_scandir(str(root), recursive=True, skip_dir_cb=lambda d: not ff.should_descend(d)))
        assert found == [str(root / "src" / "app.py")]
        assert count_files(str(root), recursive=True, skip_dir_cb=lambda d: not ff.should_descend(d)) == 1

        preview = preview_backup_scan([str(root)], ff, recursive=True, tg_enabled=True, drive_enabled=False)
        assert preview["pruned_dirs"] >= 2
        assert preview["total_files"] == 1
        assert preview["eligible_files"] == 1

        # Selective History Inspector & HistoryStore.remove_keys (backward-compatible format)
        tg_hist_file = Path(tmp) / ".tgbackup_v3_history.json"
        gd_hist_file = Path(tmp) / ".tgbackup_v3_drive_history.json"
        k1 = r"C:\Work\report.pdf::abcdef123456"
        k2 = r"C:\Work\notes.txt::999999aaaaaa"
        g1 = r"C:\Work\video.mp4::1734200000.0::2048"
        tg_hist_file.write_text(json.dumps([k1, k2]), encoding="utf-8")
        gd_hist_file.write_text(json.dumps([g1]), encoding="utf-8")

        parsed_tg = parse_history_record(k1, "Telegram")
        assert parsed_tg["path"] == r"C:\Work\report.pdf"
        assert parsed_tg["name"] == "report.pdf"
        assert "MD5 abcdef1234" in parsed_tg["meta"]

        parsed_gd = parse_history_record(g1, "Google Drive")
        assert parsed_gd["path"] == r"C:\Work\video.mp4"
        assert "2.0 KB" in parsed_gd["meta"]

        records = load_history_records(str(tg_hist_file), str(gd_hist_file))
        assert len(records) == 3

        assert remove_history_keys(str(tg_hist_file), {k1}) == 1
        assert json.loads(tg_hist_file.read_text(encoding="utf-8")) == [k2]

        hs = HistoryStore(str(tg_hist_file), debounce_seconds=60.0)
        assert k2 in hs
        assert hs.remove_keys({k2}) == 1
        assert k2 not in hs
        assert json.loads(tg_hist_file.read_text(encoding="utf-8")) == []

        # Queue CSV export
        q_items = {
            "Telegram::C:/a/report.pdf": {
                "path": "C:/a/report.pdf",
                "size": 1024,
                "source": "C:/a",
                "destination": "Telegram",
                "status": "Completed",
                "progress": 1.0,
                "retries": 0,
                "updated_at": "18:00:01",
                "detail": "Uploaded to Telegram",
            },
            "Google Drive::C:/a/fail.zip": {
                "path": "C:/a/fail.zip",
                "size": 2048,
                "source": "C:/a",
                "destination": "Google Drive",
                "status": "Error",
                "progress": 0.0,
                "retries": 4,
                "updated_at": "18:00:05",
                "detail": "Timeout",
            },
        }
        q_csv = Path(tmp) / "queue.csv"
        exported = export_queue_csv(q_items, list(q_items.keys()), str(q_csv))
        assert exported == 2
        with open(q_csv, encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        assert len(rows) == 3
        assert rows[1][0] == "report.pdf" and rows[1][6] == "Completed"
        assert rows[2][0] == "fail.zip" and rows[2][10] == "Timeout"


def test_v55_custom_extensions_folder_coverage_and_dest_filter():
    assert VERSION.startswith("v5.")

    # Custom extension normalization
    assert parse_extensions("md, .psd; *.yml  .MD") == [".md", ".psd", ".yml"]
    assert parse_extensions([".epub", "heic", ""]) == [".epub", ".heic"]
    assert parse_extensions("") == []

    ff = FileFilter(
        exts=parse_extensions("md, .psd"),
        smart_ignore=True,
        ignore_patterns=IGNORE_PRESETS["Dev Artifacts"],
    )
    assert ff.should_include_path("notes.md")[0]
    assert ff.should_include_path("design.PSD")[0]
    assert not ff.should_include_path("photo.jpg")[0]

    # Fast path-index extraction & per-folder coverage telemetry
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "workspace"
        (root / "sub").mkdir(parents=True)
        (root / "node_modules" / "pkg").mkdir(parents=True)

        backed = root / "readme.md"
        backed.write_text("done", encoding="utf-8")
        pending = root / "sub" / "draft.psd"
        pending.write_bytes(b"123456")
        ignored_ext = root / "photo.jpg"
        ignored_ext.write_bytes(b"1234")
        ignored_tmp = root / "temp.tmp"
        ignored_tmp.write_bytes(b"1234")
        pruned = root / "node_modules" / "pkg" / "doc.md"
        pruned.write_text("skip", encoding="utf-8")

        tg_hist = {f"{backed}::deadbeef"}
        gd_hist = {f"{backed}::1734200000.0::4", f"{pending}::1734200000.0::6"}
        tg_paths, gd_paths = extract_history_paths(tg_hist, gd_hist)

        # Telegram-only coverage: backed is covered, pending is missing (1/2 = 50%)
        cov_tg = compute_folder_coverage(
            str(root), ff, recursive=True, tg_paths=tg_paths, gd_paths=gd_paths,
            tg_enabled=True, drive_enabled=False,
        )
        assert cov_tg["total_files"] == 4
        assert cov_tg["eligible_files"] == 2
        assert cov_tg["backed_up_files"] == 1
        assert cov_tg["pending_files"] == 1
        assert cov_tg["pending_bytes"] == 6
        assert abs(cov_tg["coverage_pct"] - 50.0) < 1e-6

        # Drive-only coverage: both backed and pending are in gd_paths (2/2 = 100%)
        cov_gd = compute_folder_coverage(
            str(root), ff, recursive=True, tg_paths=tg_paths, gd_paths=gd_paths,
            tg_enabled=False, drive_enabled=True,
        )
        assert cov_gd["eligible_files"] == 2
        assert cov_gd["backed_up_files"] == 2
        assert cov_gd["pending_files"] == 0
        assert abs(cov_gd["coverage_pct"] - 100.0) < 1e-6

        # Both destinations enabled: pending still missing from Telegram (1/2 = 50%)
        cov_both = compute_folder_coverage(
            str(root), ff, recursive=True, tg_paths=tg_paths, gd_paths=gd_paths,
            tg_enabled=True, drive_enabled=True,
        )
        assert cov_both["backed_up_files"] == 1
        assert cov_both["pending_files"] == 1

    # Queue destination filtering (preserving backward compatibility)
    q_items = {
        "Telegram::C:/a/r.pdf": {"path": "C:/a/r.pdf", "source": "C:/a", "destination": "Telegram", "status": "Completed"},
        "Google Drive::C:/a/r.pdf": {"path": "C:/a/r.pdf", "source": "C:/a", "destination": "Google Drive", "status": "Uploading"},
        "Telegram::C:/b/e.txt": {"path": "C:/b/e.txt", "source": "C:/b", "destination": "Telegram", "status": "Error"},
    }
    order = list(q_items.keys())
    assert len(filter_queue_items(q_items, order)) == 3
    assert len(filter_queue_items(q_items, order, dest_filter="All Destinations")) == 3
    assert [k for k, _ in filter_queue_items(q_items, order, dest_filter="Telegram")] == [
        "Telegram::C:/a/r.pdf", "Telegram::C:/b/e.txt",
    ]
    assert [k for k, _ in filter_queue_items(q_items, order, dest_filter="Google Drive")] == [
        "Google Drive::C:/a/r.pdf",
    ]
    assert [k for k, _ in filter_queue_items(q_items, order, status_filter="Errors", dest_filter="Telegram")] == [
        "Telegram::C:/b/e.txt",
    ]


def test_v56_destination_analytics_and_history_audit():
    assert VERSION.startswith("v5.")

    # Backward compatibility with legacy .tgbackup_v4_stats.json without by_destination
    with tempfile.TemporaryDirectory() as tmp:
        stats_path = os.path.join(tmp, ".tgbackup_v4_stats.json")
        legacy_payload = {
            "date": date.today().isoformat(),
            "today": {"uploaded": 1, "bytes": 100, "errors": 0, "skipped": 0},
            "all_time": {"uploaded": 5, "bytes": 500, "errors": 0, "skipped": 1},
        }
        Path(stats_path).write_text(json.dumps(legacy_payload), encoding="utf-8")

        sm = StatsManager(stats_path)
        assert sm.destination_breakdown() == []
        sm.record_upload(3000, filename="deck.pdf", destination="Google Drive")
        sm.record_upload(1000, filename="note.txt", destination="Telegram")
        sm.record_destination_error("Google Drive")
        # record_destination_error must NOT double-count global today/all_time errors
        assert sm.snapshot()["data"]["today"].get("errors", 0) == 0
        sm.record_error(destination="Telegram")
        assert sm.snapshot()["data"]["today"]["errors"] == 1
        sm.flush()

        # Reload from disk and verify destination breakdown persistence
        sm2 = StatsManager(stats_path)
        bd = sm2.destination_breakdown()
        assert len(bd) == 2
        assert bd[0]["destination"] == "Google Drive"
        assert bd[0]["uploaded"] == 1 and bd[0]["bytes"] == 3000 and bd[0]["errors"] == 1
        assert bd[1]["destination"] == "Telegram"
        assert bd[1]["uploaded"] == 1 and bd[1]["bytes"] == 1000 and bd[1]["errors"] == 1
        assert abs(bd[0]["share"] + bd[1]["share"] - 1.0) < 1e-6

        # Stale history audit & missing-file pruning
        keep_file = Path(tmp) / "present.pdf"
        keep_file.write_bytes(b"keep")
        gone_tg = Path(tmp) / "deleted_tg.txt"
        gone_gd = Path(tmp) / "deleted_gd.zip"

        tg_hist = Path(tmp) / ".tgbackup_v3_history.json"
        gd_hist = Path(tmp) / ".tgbackup_v3_drive_history.json"
        tg_keep_key = f"{keep_file}::1111"
        tg_gone_key = f"{gone_tg}::2222"
        gd_gone_key = f"{gone_gd}::1734200000.0::4096"
        tg_hist.write_text(json.dumps([tg_keep_key, tg_gone_key]), encoding="utf-8")
        gd_hist.write_text(json.dumps([gd_gone_key]), encoding="utf-8")

        records = annotate_history_existence(load_history_records(str(tg_hist), str(gd_hist)))
        assert len(records) == 3
        only_missing = filter_history_records(records, dest_filter="Missing on disk")
        assert len(only_missing) == 2
        assert len(filter_history_records(records, query="present")) == 1

        tg_missing, gd_missing = find_missing_history_keys(records)
        assert tg_missing == {tg_gone_key}
        assert gd_missing == {gd_gone_key}

        assert remove_history_keys(str(tg_hist), tg_missing) == 1
        assert remove_history_keys(str(gd_hist), gd_missing) == 1
        assert json.loads(tg_hist.read_text(encoding="utf-8")) == [tg_keep_key]
        assert json.loads(gd_hist.read_text(encoding="utf-8")) == []


def test_v57_pending_explorer_and_readiness_diagnostics():
    assert VERSION.startswith("v5.")

    ff = FileFilter(
        exts=[".md", ".txt"],
        smart_ignore=True,
        ignore_patterns=["node_modules/*", "*.tmp"],
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "docs"
        (root / "sub").mkdir(parents=True)
        (root / "node_modules" / "pkg").mkdir(parents=True)

        both_missing = root / "todo.md"
        both_missing.write_text("pending both", encoding="utf-8")
        gd_only_missing = root / "notes.txt"
        gd_only_missing.write_text("tg already has me", encoding="utf-8")
        already_both = root / "done.txt"
        already_both.write_text("complete", encoding="utf-8")
        ignored_dir_file = root / "node_modules" / "pkg" / "readme.md"
        ignored_dir_file.write_text("skip dir", encoding="utf-8")
        empty_file = root / "sub" / "empty.txt"
        empty_file.write_bytes(b"")

        tg_hist = {
            f"{gd_only_missing}::hash1",
            f"{already_both}::hash2",
        }
        gd_hist = {
            f"{already_both}::1734200000.0::8",
        }
        tg_paths, gd_paths = extract_history_paths(tg_hist, gd_hist)

        res = collect_pending_files(
            [str(root)],
            ff,
            recursive=True,
            tg_paths=tg_paths,
            gd_paths=gd_paths,
            tg_enabled=True,
            drive_enabled=True,
            limit=10,
        )
        assert res["total_pending"] == 2
        assert res["total_bytes"] == len("pending both") + len("tg already has me")
        assert not res["truncated"]
        by_name = {item["name"]: item for item in res["items"]}
        assert set(by_name.keys()) == {"todo.md", "notes.txt"}
        assert by_name["todo.md"]["dest_label"] == "TG + Drive"
        assert by_name["todo.md"]["missing_tg"] and by_name["todo.md"]["missing_gd"]
        assert by_name["notes.txt"]["dest_label"] == "Google Drive"
        assert not by_name["notes.txt"]["missing_tg"] and by_name["notes.txt"]["missing_gd"]

        # Truncation when limit=1
        trunc_res = collect_pending_files(
            [str(root)],
            ff,
            recursive=True,
            tg_paths=tg_paths,
            gd_paths=gd_paths,
            tg_enabled=True,
            drive_enabled=True,
            limit=1,
        )
        assert trunc_res["total_pending"] == 2
        assert len(trunc_res["items"]) == 1
        assert trunc_res["truncated"] is True

        # Filtering helper including >50 MB (TG Skip)
        synthetic = list(res["items"]) + [{
            "path": str(root / "video.mp4"),
            "name": "video.mp4",
            "folder": str(root),
            "size": 60 * 1024 * 1024,
            "category": "🎬 Videos",
            "missing_tg": False,
            "missing_gd": True,
            "oversized_tg": True,
            "dest_label": "Drive (>50MB)",
        }]
        assert len(filter_pending_files(synthetic, query="todo")) == 1
        assert len(filter_pending_files(synthetic, dest_filter="Telegram")) == 1
        assert len(filter_pending_files(synthetic, dest_filter="Google Drive")) == 3
        assert [x["name"] for x in filter_pending_files(synthetic, dest_filter=">50 MB (TG Skip)")] == ["video.mp4"]

        # Readiness diagnostics: Healthy vs Attention vs Offline
        healthy = evaluate_backup_readiness(
            watch_folders=[str(root)],
            tg_enabled=True,
            tg_configured=True,
            drive_enabled=False,
            running=True,
            network_ok=True,
            tg_live_ok=True,
            tg_live_note="@mybackupbot",
            missing_history_count=0,
            writable_paths=[str(root / "dummy.json")],
        )
        assert healthy["overall"] == "Healthy"
        assert healthy["score"] == 100
        assert healthy["errors"] == 0 and healthy["warnings"] == 0

        attention = evaluate_backup_readiness(
            watch_folders=[str(root), str(Path(tmp) / "missing_dir")],
            tg_enabled=True,
            tg_configured=True,
            drive_enabled=False,
            running=True,
            quiet_paused=True,
            network_ok=True,
            queue_errors=3,
            missing_history_count=2,
        )
        assert attention["overall"] == "Attention"
        assert attention["warnings"] >= 3
        by_id = {c["id"]: c for c in attention["checks"]}
        assert by_id["folders"]["status"] == "warn"
        assert by_id["queue_engine"]["action"] == "retry_failed"
        assert by_id["storage_history"]["action"] == "open_history"

        offline = evaluate_backup_readiness(
            watch_folders=[str(root)],
            tg_enabled=True,
            tg_configured=True,
            running=True,
            network_ok=False,
        )
        assert offline["overall"] == "Offline"

        report_txt = format_diagnostics_report(attention)
        assert "TelegramBackup v5." in report_txt
        assert "Overall Status: Attention" in report_txt
        assert "[WARN] Watched Folders:" in report_txt


def test_v58_duplicate_scanner_and_caption_templates():
    assert VERSION.startswith("v5.")

    # 1. Custom Telegram Caption Templates + HTML escaping + unknown placeholder safety
    std_cap = build_telegram_caption("a<b&c>.txt", 2048, machine_id="PC01", timestamp="2026-12-22 10:00:00")
    assert f"TelegramBackup {VERSION}" in std_cap
    assert "a&lt;b&amp;c&gt;.txt" in std_cap

    compact_cap = build_telegram_caption(
        "C:/work/my_<report>.pdf",
        1048576,
        machine_id="PC01",
        timestamp="2026-12-22 10:05:00",
        template=CAPTION_PRESETS["Compact"],
    )
    assert "my_&lt;report&gt;.pdf" in compact_cap
    assert "1.00 MB" in compact_cap
    assert "PC01" in compact_cap

    detailed_cap = build_telegram_caption(
        "photo.png",
        4096,
        machine_id="PC99",
        timestamp="2026-12-22 18:30:00",
        template="[{folder}] {category} {date} {time} {unknown_tok}",
        folder="Vacation <2026>",
    )
    assert "[Vacation &lt;2026&gt;]" in detailed_cap
    assert "Images" in detailed_cap
    assert "2026-12-22 18:30:00" in detailed_cap
    assert "{unknown_tok}" in detailed_cap

    # Uploader accepts optional caption_template while remaining backward compatible
    up = Uploader("tok", "chat", {"log": lambda *_: None, "stat": lambda *_: None, "count": lambda *_: None, "skip": lambda *_: None, "speed": lambda *_: None}, caption_template=CAPTION_PRESETS["Minimal"])
    assert up.caption_template == CAPTION_PRESETS["Minimal"]

    # 2. Local Duplicate Files Scanner & CSV Export
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "watched"
        (root / "sub").mkdir(parents=True)
        (root / "node_modules").mkdir(parents=True)

        payload_a = b"identical-content-block-" * 5000  # >100 KB tests partial + full MD5
        payload_b = b"unique-content-block-" * 100
        payload_same_len = (b"X" * (len(payload_a) - 1)) + b"Y"

        f1 = root / "archive.bin"
        f2 = root / "sub" / "archive_copy.bin"
        f3 = root / "same_size_different.bin"
        f4 = root / "unique.txt"
        f5 = root / "empty.txt"
        f6 = root / "node_modules" / "archive_ignored.bin"

        f1.write_bytes(payload_a)
        f2.write_bytes(payload_a)
        f3.write_bytes(payload_same_len)
        f4.write_bytes(payload_b)
        f5.write_bytes(b"")
        f6.write_bytes(payload_a)

        ff = FileFilter(exts=[], smart_ignore=True, ignore_patterns=["node_modules/*"])
        tg_paths, gd_paths = extract_history_paths({f"{f1}::abc"}, set())
        rep = scan_duplicate_files(
            [str(root)],
            file_filter=ff,
            recursive=True,
            tg_paths=tg_paths,
            gd_paths=gd_paths,
        )
        assert rep["total_groups"] == 1
        assert rep["total_duplicate_files"] == 1
        assert rep["total_wasted_bytes"] == len(payload_a)
        grp = rep["groups"][0]
        assert grp["count"] == 2
        paths_map = {Path(e["path"]).name: e for e in grp["paths"]}
        assert set(paths_map.keys()) == {"archive.bin", "archive_copy.bin"}
        assert paths_map["archive.bin"]["in_tg"] is True
        assert paths_map["archive_copy.bin"]["in_tg"] is False

        csv_out = Path(tmp) / "dups.csv"
        rows_written = export_duplicates_csv(rep, str(csv_out))
        assert rows_written == 2
        with open(csv_out, encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        assert rows[0][0] == "Group" and len(rows) == 3


def test_v59_folder_routing_storage_analyzer_and_palette():
    assert VERSION.startswith("v5.")

    # 1. Per-folder destination routing normalization & matching
    assert normalize_folder_dest_mode("Telegram Only") == "telegram"
    assert normalize_folder_dest_mode("gd") == "drive"
    assert normalize_folder_dest_mode(None) == "both"
    assert format_folder_dest_label("telegram") == "Telegram Only"
    assert format_folder_dest_label("drive") == "Drive Only"
    assert format_folder_dest_label("both") == "TG + Drive"

    with tempfile.TemporaryDirectory() as tmp:
        root_tg = Path(tmp) / "Photos"
        root_gd = Path(tmp) / "Videos"
        root_sub = root_gd / "Clips"
        root_tg.mkdir(parents=True)
        root_sub.mkdir(parents=True)

        f_photo = root_tg / "pic.jpg"
        f_clip = root_sub / "movie.mp4"
        f_ignored = root_tg / "node_modules" / "skip.js"
        (root_tg / "node_modules").mkdir()
        f_photo.write_bytes(b"img" * 500)
        f_clip.write_bytes(b"vid" * 2000)
        f_ignored.write_bytes(b"js" * 100)

        folder_dests = {
            str(root_tg): "telegram",
            str(root_gd): "drive",
        }
        assert match_folder_dest_mode(str(f_photo), folder_dests) == "telegram"
        assert match_folder_dest_mode(str(f_clip), folder_dests) == "drive"
        assert resolve_folder_route(str(f_photo), folder_dests, tg_enabled=True, drive_enabled=True) == (True, False)
        assert resolve_folder_route(str(f_clip), folder_dests, tg_enabled=True, drive_enabled=True) == (False, True)
        # Respects global toggle when disabled
        assert resolve_folder_route(str(f_clip), folder_dests, tg_enabled=True, drive_enabled=False) == (False, False)

        # Coverage, Pending Explorer, and Preview Scan honor folder_destinations
        ff = FileFilter(exts=[], smart_ignore=True, ignore_patterns=["node_modules/*"])
        tg_paths, gd_paths = extract_history_paths({f"{f_photo}::abc"}, set())
        cov_tg = compute_folder_coverage(
            str(root_tg), ff, recursive=True, tg_paths=tg_paths, gd_paths=gd_paths,
            tg_enabled=True, drive_enabled=True, folder_destinations=folder_dests,
        )
        assert cov_tg["eligible_files"] == 1 and cov_tg["backed_up_files"] == 1 and cov_tg["pending_files"] == 0

        pending = collect_pending_files(
            [str(root_tg), str(root_gd)], ff, recursive=True,
            tg_paths=tg_paths, gd_paths=gd_paths, tg_enabled=True, drive_enabled=True,
            folder_destinations=folder_dests,
        )
        assert pending["total_pending"] == 1
        assert pending["items"][0]["dest_label"] == "Google Drive"
        assert pending["items"][0]["missing_tg"] is False and pending["items"][0]["missing_gd"] is True

        prev = preview_backup_scan(
            [str(root_tg), str(root_gd)], ff, recursive=True,
            tg_history={f"{f_photo}::{fhash(str(f_photo))}"}, drive_history=set(),
            tg_enabled=True, drive_enabled=True, folder_destinations=folder_dests,
        )
        assert prev["eligible_files"] == 1 and prev["duplicate_files"] == 1

        # FolderWatcher routes to the matching sink only
        tg_sink = Sink()
        gd_sink = Sink()
        watcher = FolderWatcher(
            [tg_sink, gd_sink], [], lambda *_: None,
            stability_enabled=False, file_filter=ff,
            folder_destinations=folder_dests, folder_path=str(root_tg),
            tg_sink=tg_sink, drive_sink=gd_sink, tg_enabled=True, drive_enabled=True,
        )
        watcher.on_created(type("E", (), {"is_directory": False, "src_path": str(f_photo)})())
        assert tg_sink.event.wait(2.0)
        assert str(f_photo) in tg_sink.items
        assert str(f_photo) not in gd_sink.items

        # 2. Local Storage & Large-File Footprint Analyzer + CSV Export
        fp = analyze_storage_footprint([str(root_tg), str(root_gd)], ff, recursive=True, top_n=10)
        assert fp["total_files"] == 2  # node_modules pruned
        assert fp["pruned_dirs"] >= 1
        assert fp["eligible_files"] == 2
        assert fp["eligible_bytes"] == f_photo.stat().st_size + f_clip.stat().st_size
        assert fp["largest_files"][0]["name"] == "movie.mp4"
        assert len(fp["by_category"]) == 2
        assert len(fp["by_folder"]) == 2

        fp_csv = Path(tmp) / "footprint.csv"
        written = export_footprint_csv(fp, str(fp_csv))
        assert written == 6  # 2 categories + 2 folders + 2 largest files
        with open(fp_csv, encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        assert rows[0][0] == "Section" and len(rows) == 7

    # 3. Command Palette entry filtering
    sample_cmds = [
        {"title": "Storage Footprint Analyzer", "category": "Tools", "keywords": "disk size", "shortcut": ""},
        {"title": "Go to Settings", "category": "Navigation", "keywords": "config", "shortcut": "Ctrl+7"},
    ]
    assert len(filter_command_palette_entries(sample_cmds, "")) == 2
    assert len(filter_command_palette_entries(sample_cmds, "tools disk")) == 1
    assert filter_command_palette_entries(sample_cmds, "ctrl+7")[0]["title"] == "Go to Settings"


def test_v510_modified_detector_and_daily_schedule():
    assert VERSION.startswith("v5.")

    with tempfile.TemporaryDirectory() as tmp:
        root_both = Path(tmp) / "Docs"
        root_tg = Path(tmp) / "Notes"
        pruned = root_both / "node_modules"
        root_both.mkdir(parents=True)
        root_tg.mkdir(parents=True)
        pruned.mkdir(parents=True)

        f_unchanged = root_both / "stable.txt"
        f_edited = root_both / "report.txt"
        f_new = root_both / "brand_new.txt"
        f_tg_edited = root_tg / "memo.md"
        f_ignored = pruned / "pkg.js"

        f_unchanged.write_text("same-content", encoding="utf-8")
        f_edited.write_text("old-content", encoding="utf-8")
        f_tg_edited.write_text("memo-v1", encoding="utf-8")
        f_ignored.write_text("ignored-v1", encoding="utf-8")

        st_unchanged = f_unchanged.stat()
        st_edited = f_edited.stat()

        tg_hist = {
            f"{f_unchanged}::{fhash(str(f_unchanged))}",
            f"{f_edited}::{fhash(str(f_edited))}",
            f"{f_tg_edited}::{fhash(str(f_tg_edited))}",
            f"{f_ignored}::{fhash(str(f_ignored))}",
            "malformed_without_sep",
        }
        gd_hist = {
            f"{f_unchanged}::{st_unchanged.st_mtime}::{st_unchanged.st_size}",
            f"{f_edited}::{st_edited.st_mtime}::{st_edited.st_size}",
            f"{f_tg_edited}::{f_tg_edited.stat().st_mtime}::{f_tg_edited.stat().st_size}",
            "bad::entry",
        }

        tg_idx, gd_idx = extract_latest_history_index(tg_hist, gd_hist)
        assert len(tg_idx) == 4 and len(gd_idx) == 3

        # Now edit f_edited, f_tg_edited, f_ignored on disk, and create untracked f_new
        f_edited.write_text("new-updated-content-longer", encoding="utf-8")
        os.utime(f_edited, (st_edited.st_atime, st_edited.st_mtime + 10.0))
        f_tg_edited.write_text("memo-v2-edited", encoding="utf-8")
        f_ignored.write_text("ignored-v2", encoding="utf-8")
        f_new.write_text("never-backed-up", encoding="utf-8")

        ff = FileFilter(exts=[], smart_ignore=True, ignore_patterns=["node_modules/*"])
        folder_dests = {str(root_tg): "telegram"}
        rep = detect_modified_files(
            [str(root_both), str(root_tg)],
            file_filter=ff,
            recursive=True,
            tg_history=tg_hist,
            drive_history=gd_hist,
            tg_enabled=True,
            drive_enabled=True,
            folder_destinations=folder_dests,
        )
        assert rep["cancelled"] is False
        assert rep["checked_tracked"] == 3  # unchanged, edited, tg_edited (node_modules pruned, f_new untracked)
        assert rep["total_modified"] == 2
        by_name = {item["name"]: item for item in rep["items"]}
        assert "stable.txt" not in by_name
        assert "brand_new.txt" not in by_name
        assert "pkg.js" not in by_name
        assert by_name["report.txt"]["dest_label"] == "TG + Drive"
        assert by_name["report.txt"]["changed_tg"] is True and by_name["report.txt"]["changed_gd"] is True
        assert by_name["memo.md"]["dest_label"] == "Telegram"
        assert by_name["memo.md"]["changed_tg"] is True and by_name["memo.md"]["changed_gd"] is False

        assert len(filter_modified_files(rep["items"], "", "Google Drive")) == 1
        assert len(filter_modified_files(rep["items"], "memo", "Telegram")) == 1
        assert len(filter_modified_files(rep["items"], "no_match", "All")) == 0

        csv_out = Path(tmp) / "modified.csv"
        written = export_modified_csv(rep, str(csv_out))
        assert written == 2
        with open(csv_out, encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        assert rows[0][0] == "File" and len(rows) == 3

    # Daily scheduled auto-scan logic
    mon_evening = datetime(2026, 12, 21, 21, 5)   # Monday
    mon_morning = datetime(2026, 12, 21, 9, 0)
    sat_evening = datetime(2026, 12, 26, 21, 5)   # Saturday
    assert should_run_scheduled_scan(False, False, False, True, "21:00", None, mon_evening) is False
    assert should_run_scheduled_scan(True, True, False, True, "21:00", None, mon_evening) is False
    assert should_run_scheduled_scan(True, False, True, True, "21:00", None, mon_evening) is False
    assert should_run_scheduled_scan(True, False, False, False, "21:00", None, mon_evening) is False
    assert should_run_scheduled_scan(True, False, False, True, "bad", None, mon_evening) is False
    assert should_run_scheduled_scan(True, False, False, True, "21:00", None, mon_morning) is False
    assert should_run_scheduled_scan(True, False, False, True, "21:00", None, mon_evening) is True
    assert should_run_scheduled_scan(True, False, False, True, "21:00", "2026-12-21", mon_evening) is False
    assert should_run_scheduled_scan(True, False, False, True, "21:00", None, sat_evening, weekdays_only=True) is False
    assert should_run_scheduled_scan(True, False, False, True, "21:00", None, sat_evening, weekdays_only=False) is True


def test_v511_priority_queue_recent_transfers_and_audit_report():
    assert VERSION.startswith("v5.")
    assert normalize_priority_mode("Smallest Files First") == "smallest"
    assert normalize_priority_mode("LARGEST") == "largest"
    assert normalize_priority_mode("unknown") == "fifo"
    assert format_queue_priority("smallest") == "Smallest Files First"
    assert parse_queue_priority("Largest Files First") == "largest"

    with tempfile.TemporaryDirectory() as tmp:
        small_f = Path(tmp) / "tiny.txt"
        mid_f = Path(tmp) / "mid.bin"
        big_f = Path(tmp) / "big.zip"
        urgent_f = Path(tmp) / "urgent.pdf"
        small_f.write_bytes(b"a" * 10)
        mid_f.write_bytes(b"b" * 500)
        big_f.write_bytes(b"c" * 5000)
        urgent_f.write_bytes(b"d" * 2000)

        # 1. PriorityPathQueue FIFO + urgent jump + Smallest + Largest + live set_mode + promote
        pq = PriorityPathQueue(mode="fifo")
        pq.put(str(big_f))
        pq.put(str(small_f))
        pq.put(str(urgent_f), priority=True)
        assert pq.get(timeout=0.5) == str(urgent_f)
        assert pq.get(timeout=0.5) == str(big_f)
        assert pq.get(timeout=0.5) == str(small_f)
        assert pq.empty()

        pq_small = PriorityPathQueue(mode="smallest")
        pq_small.put(str(big_f))
        pq_small.put(str(small_f))
        pq_small.put(str(mid_f))
        assert pq_small.promote(str(big_f)) is True
        assert pq_small.promote(str(Path(tmp) / "missing.txt")) is False
        assert pq_small.get(timeout=0.5) == str(big_f)  # promoted urgent item goes first
        assert pq_small.get(timeout=0.5) == str(small_f)
        assert pq_small.get(timeout=0.5) == str(mid_f)

        pq_dyn = PriorityPathQueue(mode="smallest")
        pq_dyn.put(str(small_f))
        pq_dyn.put(str(big_f))
        pq_dyn.put(str(mid_f))
        assert pq_dyn.set_mode("largest") == "largest"
        assert pq_dyn.get(timeout=0.5) == str(big_f)
        assert pq_dyn.get(timeout=0.5) == str(mid_f)
        assert pq_dyn.get(timeout=0.5) == str(small_f)

        # 2. Uploader & DriveUploader priority integration
        events = []
        cbs = {
            "log": lambda *_: None,
            "stat": lambda *_: None,
            "count": lambda *_: None,
            "skip": lambda *_: None,
            "speed": lambda *_: None,
            "item": lambda p, d, s, pr, r, det="": events.append((p, d, s, det)),
        }
        up = Uploader("tok", "chat", cbs, history_path=str(Path(tmp) / "tg_hist.json"), priority_mode="smallest")
        up.enqueue(str(big_f))
        up.enqueue(str(small_f))
        up.enqueue(str(urgent_f), priority=True)
        assert up.q.get(timeout=0.5) == str(urgent_f)
        assert up.q.get(timeout=0.5) == str(small_f)
        assert up.q.get(timeout=0.5) == str(big_f)

        du = DriveUploader(object(), "", {**cbs, "success": lambda *_: None},
                           history_path=str(Path(tmp) / "gd_hist.json"), priority_mode="largest")
        du.enqueue(str(small_f))
        du.enqueue(str(big_f))
        assert du.promote(str(small_f)) is True
        assert du.queue.get(timeout=0.5) == str(small_f)
        assert du.queue.get(timeout=0.5) == str(big_f)

        # 3. Persistent recent_transfers in StatsManager + legacy compatibility
        legacy_stats_path = Path(tmp) / "legacy_stats.json"
        legacy_stats_path.write_text(json.dumps({
            "date": date.today().isoformat(),
            "today": {"uploaded": 2, "bytes": 1024},
            "all_time": {"uploaded": 10, "bytes": 4096},
        }), encoding="utf-8")
        sm_legacy = StatsManager(str(legacy_stats_path))
        assert sm_legacy.recent_transfers_list() == []
        sm_legacy.record_upload(512, filename="notes.md", destination="Telegram", file_path=str(small_f))
        sm_legacy.record_upload(4096, filename="archive.zip", destination="Google Drive", file_path=str(big_f))
        sm_legacy.flush()

        sm_reloaded = StatsManager(str(legacy_stats_path))
        recent = sm_reloaded.recent_transfers_list()
        assert len(recent) == 2
        assert recent[0]["name"] == "big.zip" and recent[0]["destination"] == "Google Drive"
        assert recent[1]["name"] == "tiny.txt" and recent[1]["destination"] == "Telegram"
        assert len(filter_recent_transfers(recent, "big", "All")) == 1
        assert len(filter_recent_transfers(recent, "", "Telegram")) == 1

        # 4. Audit report generation + HTML & Markdown export (secret-free)
        report = generate_backup_audit_report(
            sm_reloaded.snapshot(),
            [tmp],
            folder_coverage={tmp: {"eligible_files": 4, "backed_up_files": 2, "pending_files": 2, "coverage_pct": 50.0}},
            folder_destinations={tmp: "both"},
            tg_enabled=True,
            drive_enabled=True,
            queue_summary={"pending": 1, "errors": 0},
            health="Healthy",
            version=VERSION,
            machine_id="TESTMACHINE",
        )
        assert report["summary"]["all_time_uploaded"] == 12
        assert report["summary"]["watched_folders"] == 1
        assert len(report["recent_transfers"]) == 2

        html_out = Path(tmp) / "audit.html"
        md_out = Path(tmp) / "audit.md"
        assert export_backup_report_html(report, str(html_out)) == 2
        assert export_backup_report_md(report, str(md_out)) == 2
        html_txt = html_out.read_text(encoding="utf-8")
        md_txt = md_out.read_text(encoding="utf-8")
        assert f"TelegramBackup {VERSION}" in html_txt and "big.zip" in html_txt
        assert f"# TelegramBackup {VERSION}" in md_txt and "50.0%" in md_txt


def test_v512_daily_quota_and_filtered_archive():
    assert VERSION.startswith("v5.")

    # 1. Quota parsing, formatting & evaluation
    assert parse_data_quota(0) == 0
    assert parse_data_quota("Off") == 0
    assert parse_data_quota("Unlimited") == 0
    assert parse_data_quota("250 MB") == 250
    assert parse_data_quota("1.5 GB") == 1536
    assert parse_data_quota("2 GB") == 2048
    assert parse_data_quota("bad") == 0
    assert format_data_quota(0) == "Off"
    assert format_data_quota(500) == "500 MB"
    assert format_data_quota(1024) == "1 GB"
    assert format_data_quota(1536) == "1.5 GB"

    today_d = date(2026, 12, 26)
    off_q = evaluate_daily_quota(500 * 1024 * 1024, 0, today=today_d)
    assert off_q["enabled"] is False and off_q["paused"] is False

    half_q = evaluate_daily_quota(512 * 1024 * 1024, 1024, today=today_d)
    assert half_q["enabled"] is True
    assert half_q["reached"] is False
    assert half_q["paused"] is False
    assert abs(half_q["pct"] - 0.5) < 1e-6
    assert half_q["remaining_bytes"] == 512 * 1024 * 1024

    hit_q = evaluate_daily_quota(1024 * 1024 * 1024, 1024, today=today_d)
    assert hit_q["reached"] is True and hit_q["paused"] is True and hit_q["overridden"] is False

    ovr_q = evaluate_daily_quota(1024 * 1024 * 1024, 1024, overridden_date="2026-12-26", today=today_d)
    assert ovr_q["reached"] is True and ovr_q["overridden"] is True and ovr_q["paused"] is False

    stale_ovr = evaluate_daily_quota(1024 * 1024 * 1024, 1024, overridden_date="2026-12-25", today=today_d)
    assert stale_ovr["overridden"] is False and stale_ovr["paused"] is True

    # Readiness diagnostics & audit report include daily quota when enabled
    with tempfile.TemporaryDirectory() as tmp:
        diag = evaluate_backup_readiness(
            watch_folders=[tmp],
            tg_enabled=True,
            tg_configured=True,
            running=True,
            daily_quota_mb=1024,
            today_bytes=1024 * 1024 * 1024,
        )
        q_chk = [c for c in diag["checks"] if c["id"] == "daily_quota"]
        assert len(q_chk) == 1 and q_chk[0]["status"] == "warn" and q_chk[0]["action"] == "override_quota"

        rep = generate_backup_audit_report({}, [tmp], daily_quota_mb=2048)
        assert rep["summary"]["daily_quota_mb"] == 2048

        # 2. Filtered folder archive & stale staging cleanup
        src = Path(tmp) / "Project"
        (src / "sub").mkdir(parents=True)
        (src / "node_modules").mkdir()
        f_doc = src / "readme.txt"
        f_nested = src / "sub" / "notes.md"
        f_temp = src / "~$draft.docx"
        f_pruned = src / "node_modules" / "lib.js"
        f_doc.write_text("hello telegram backup", encoding="utf-8")
        f_nested.write_text("# nested markdown", encoding="utf-8")
        f_temp.write_text("office temp", encoding="utf-8")
        f_pruned.write_text("console.log(1);", encoding="utf-8")

        ff = FileFilter(exts=[], smart_ignore=True, ignore_patterns=["node_modules/*"])
        out_zip = Path(tmp) / "out" / "project.zip"
        res = create_folder_archive(str(src), str(out_zip), file_filter=ff, recursive=True)
        assert res["cancelled"] is False
        assert res["files_added"] == 2
        assert res["filtered_files"] == 1  # ~$draft.docx filtered; node_modules pruned
        assert out_zip.is_file() and res["zip_bytes"] > 0
        with zipfile.ZipFile(out_zip, "r") as zf:
            names = sorted(zf.namelist())
            assert names == ["Project/readme.txt", "Project/sub/notes.md"]

        # Non-matching filter produces no empty zip
        empty_zip = Path(tmp) / "out" / "empty.zip"
        ff_none = FileFilter(exts=[".xyz"], smart_ignore=True)
        res_empty = create_folder_archive(str(src), str(empty_zip), file_filter=ff_none)
        assert res_empty["files_added"] == 0 and res_empty["zip_path"] == "" and not empty_zip.exists()

        # Stale archive cleanup removes old zips and preserves fresh ones
        old_zip = Path(tmp) / "out" / "old.zip"
        old_zip.write_bytes(b"old")
        old_mtime = time.time() - 48 * 3600
        os.utime(old_zip, (old_mtime, old_mtime))
        removed = cleanup_stale_archives(str(Path(tmp) / "out"), max_age_hours=24.0)
        assert removed == 1 and not old_zip.exists() and out_zip.exists()


def test_v513_large_file_split_and_timed_snooze():
    assert VERSION.startswith("v5.")

    # 1. Chunk size clamping
    assert clamp_split_chunk_mb(45) == 45
    assert clamp_split_chunk_mb("35 MB") == 35
    assert clamp_split_chunk_mb(1) == 5
    assert clamp_split_chunk_mb(99) == 49
    assert clamp_split_chunk_mb("bad") == 45
    assert clamp_split_chunk_mb(True) == 45

    with tempfile.TemporaryDirectory() as tmp:
        # 2. Split + discover + reassemble + cleanup round-trip
        src = Path(tmp) / "archive_sample.bin"
        payload = (b"TelegramBackup-v5.13-Chunk-Test-" * 4000) + b"TAIL"
        src.write_bytes(payload)
        orig_md5 = fhash(str(src))

        stage = Path(tmp) / "stage"
        split_res = split_file_into_chunks(
            str(src),
            str(stage),
            chunk_mb=45,
            chunk_bytes_override=40000,
        )
        assert split_res["cancelled"] is False
        assert split_res["total_bytes"] == len(payload)
        assert split_res["orig_md5"] == orig_md5
        assert split_res["part_count"] >= 3
        parts = split_res["parts"]
        assert parts[0].endswith(".part001")
        assert discover_split_parts(parts[0]) == parts

        restored = Path(tmp) / "out" / "archive_restored.bin"
        re_res = reassemble_split_parts(parts[0], str(restored))
        assert re_res["cancelled"] is False
        assert re_res["parts_used"] == len(parts)
        assert re_res["total_bytes"] == len(payload)
        assert re_res["md5"] == orig_md5
        assert restored.read_bytes() == payload

        # Cancelled split cleans partial output
        stop_ev = threading.Event()
        stop_ev.set()
        cancel_res = split_file_into_chunks(str(src), str(stage / "c"), chunk_bytes_override=40000, stop_event=stop_ev)
        assert cancel_res["cancelled"] is True and cancel_res["parts"] == []

        # Stale split cleanup + explicit cleanup
        old_part = stage / "stale.bin.part001"
        old_part.write_bytes(b"123")
        old_t = time.time() - 48 * 3600
        os.utime(old_part, (old_t, old_t))
        assert cleanup_stale_splits(str(stage), max_age_hours=24.0) == 1
        assert cleanup_split_parts(parts) == len(parts)

        # 3. Uploader backward compatibility & split configuration
        cbs = {
            "log": lambda *_: None,
            "stat": lambda *_: None,
            "count": lambda *_: None,
            "skip": lambda *_: None,
            "speed": lambda *_: None,
        }
        up_default = Uploader("tok", "chat", cbs, history_path=str(Path(tmp) / "h1.json"))
        assert up_default.split_large_files is False and up_default.split_chunk_mb == 45
        up_split = Uploader("tok", "chat", cbs, history_path=str(Path(tmp) / "h2.json"), split_large_files=True, split_chunk_mb=35)
        assert up_split.split_large_files is True and up_split.split_chunk_mb == 35

        # 4. Scanner integration with >50 MB sparse file (split_large_files False vs True)
        scan_dir = Path(tmp) / "scan"
        scan_dir.mkdir()
        big_file = scan_dir / "big_clip.mp4"
        with open(big_file, "wb") as handle:
            handle.seek(52 * 1024 * 1024)
            handle.write(b"1")
        ff = FileFilter(exts=[], smart_ignore=True)

        prev_off = preview_backup_scan([str(scan_dir)], ff, tg_enabled=True, drive_enabled=False, split_large_files=False)
        assert prev_off["oversized_telegram"] == 1 and prev_off["eligible_files"] == 0
        prev_on = preview_backup_scan([str(scan_dir)], ff, tg_enabled=True, drive_enabled=False, split_large_files=True)
        assert prev_on["oversized_telegram"] == 0 and prev_on["eligible_files"] == 1
        assert prev_on["sample_eligible"][0]["split_tg"] is True

        pend_off = collect_pending_files([str(scan_dir)], ff, tg_enabled=True, drive_enabled=False, split_large_files=False)
        assert pend_off["total_pending"] == 0
        pend_on = collect_pending_files([str(scan_dir)], ff, tg_enabled=True, drive_enabled=False, split_large_files=True)
        assert pend_on["total_pending"] == 1 and pend_on["items"][0]["dest_label"] == "Telegram (Split)"

        cov_off = compute_folder_coverage(str(scan_dir), ff, tg_enabled=True, drive_enabled=False, split_large_files=False)
        assert cov_off["eligible_files"] == 0
        cov_on = compute_folder_coverage(str(scan_dir), ff, tg_enabled=True, drive_enabled=False, split_large_files=True)
        assert cov_on["eligible_files"] == 1 and cov_on["pending_files"] == 1

        # 5. Timed Backup Snooze parsing, countdown & diagnostics
        assert parse_snooze_minutes(15) == 15
        assert parse_snooze_minutes("30m") == 30
        assert parse_snooze_minutes("1 hour") == 60
        assert parse_snooze_minutes("2h") == 120
        assert parse_snooze_minutes("off") == 0
        assert format_snooze_remaining(75) == "1m 15s"
        assert format_snooze_remaining(3665) == "1h 01m"

        idle_s = evaluate_snooze_state(None, now_ts=1000.0)
        assert idle_s["active"] is False and idle_s["expired"] is False
        act_s = evaluate_snooze_state(1900.0, now_ts=1000.0)
        assert act_s["active"] is True and act_s["remaining_label"] == "15m 00s"
        exp_s = evaluate_snooze_state(1000.0, now_ts=1001.0)
        assert exp_s["active"] is False and exp_s["expired"] is True

        diag_snz = evaluate_backup_readiness(
            watch_folders=[tmp],
            tg_enabled=True,
            tg_configured=True,
            running=True,
            paused=True,
            snooze_until=time.time() + 600,
        )
        eng_chk = [c for c in diag_snz["checks"] if c["id"] == "queue_engine"]
        assert len(eng_chk) == 1 and eng_chk[0]["action"] == "cancel_snooze" and "Snoozed" in eng_chk[0]["detail"]


def test_v514_folder_rules_topic_routing_and_file_age():
    assert VERSION.startswith("v5.")

    # 1. Telegram Forum Topic / Thread ID parsing & folder routing
    assert parse_telegram_thread_id(42) == 42
    assert parse_telegram_thread_id(" 108 ") == 108
    assert parse_telegram_thread_id("#77") == 77
    assert parse_telegram_thread_id("https://t.me/c/1987654321/42") == 42
    assert parse_telegram_thread_id("https://t.me/my_supergroup/95/310") == 95
    assert parse_telegram_thread_id("0") is None
    assert parse_telegram_thread_id("off") is None
    assert parse_telegram_thread_id("not-a-topic") is None
    assert format_telegram_thread_id("https://t.me/c/12345/67") == "67"
    assert format_telegram_thread_id("") == ""

    with tempfile.TemporaryDirectory() as tmp:
        root_a = Path(tmp) / "Downloads"
        root_b = Path(tmp) / "Projects"
        sub_a = root_a / "isos"
        sub_a.mkdir(parents=True)
        root_b.mkdir(parents=True)

        f_threads = {str(root_a): "42"}
        assert resolve_folder_thread(str(sub_a / "ubuntu.iso"), f_threads, default_thread_id="10") == 42
        assert resolve_folder_thread(str(root_b / "app.py"), f_threads, default_thread_id="10") == 10
        assert resolve_folder_thread(str(root_b / "app.py"), f_threads, default_thread_id="") is None

        cbs = {
            "log": lambda *_: None,
            "stat": lambda *_: None,
            "count": lambda *_: None,
            "skip": lambda *_: None,
            "speed": lambda *_: None,
        }
        up_default = Uploader("tok", "chat", cbs, history_path=str(Path(tmp) / "h_def.json"))
        assert up_default.thread_id is None and up_default.folder_threads == {}
        up_topic = Uploader(
            "tok",
            "chat",
            cbs,
            history_path=str(Path(tmp) / "h_top.json"),
            thread_id="https://t.me/c/123456/15",
            folder_threads=f_threads,
        )
        assert up_topic.thread_id == 15
        assert resolve_folder_thread(str(root_a / "pic.png"), up_topic.folder_threads, up_topic.thread_id) == 42

        # 2. File Age Cutoff parsing, formatting, FileFilter & explain()
        assert parse_max_age_days(0) == 0
        assert parse_max_age_days("Off") == 0
        assert parse_max_age_days("7d") == 7
        assert parse_max_age_days("30 days") == 30
        assert parse_max_age_days("1 year") == 365
        assert format_max_age_days(0) == "Off"
        assert format_max_age_days(1) == "1 day"
        assert format_max_age_days(30) == "30 days"

        fresh_doc = root_a / "fresh.txt"
        old_doc = root_a / "stale.txt"
        iso_dl = root_a / "linux.iso"
        iso_proj = root_b / "distro.iso"
        for p in (fresh_doc, old_doc, iso_dl, iso_proj):
            p.write_text("payload", encoding="utf-8")

        now_ts = time.time()
        old_mtime = now_ts - (15 * 86400)
        os.utime(old_doc, (old_mtime, old_mtime))

        age_filter = FileFilter(exts=[], smart_ignore=True, max_age_days=7)
        assert age_filter.should_include_file(str(fresh_doc), now_ts=now_ts) == (True, "ok")
        ok_old, reason_old = age_filter.should_include_file(str(old_doc), now_ts=now_ts)
        assert ok_old is False and reason_old == "max_age"
        ok_exp, msg_exp = age_filter.explain(str(old_doc), size=7, mtime=old_mtime, now_ts=now_ts)
        assert ok_exp is False and "7 days" in msg_exp

        # 3. Per-folder ignore patterns across scanners & FolderWatcher
        f_ignores = {str(root_a): ["*.iso"]}
        eff_dl = resolve_folder_filter(str(root_a), age_filter, f_ignores)
        eff_proj = resolve_folder_filter(str(root_b), age_filter, f_ignores)
        assert eff_dl.should_include_path(str(iso_dl)) == (False, "ignored")
        assert eff_proj.should_include_path(str(iso_proj)) == (True, "ok")
        assert "*.iso" not in age_filter.ignore_patterns  # base filter untouched

        prev = preview_backup_scan(
            [str(root_a), str(root_b)],
            age_filter,
            tg_enabled=True,
            drive_enabled=False,
            folder_ignore_patterns=f_ignores,
        )
        # fresh.txt (root_a) + distro.iso (root_b) are eligible; linux.iso ignored; stale.txt max_age
        assert prev["eligible_files"] == 2
        assert prev["filtered_reasons"]["ignored"] == 1
        assert prev["filtered_reasons"]["max_age"] == 1

        pend = collect_pending_files(
            [str(root_a), str(root_b)],
            age_filter,
            tg_enabled=True,
            drive_enabled=False,
            folder_ignore_patterns=f_ignores,
        )
        pend_names = sorted(item["name"] for item in pend["items"])
        assert pend_names == ["distro.iso", "fresh.txt"]

        cov_a = compute_folder_coverage(str(root_a), age_filter, folder_ignore_patterns=f_ignores)
        cov_b = compute_folder_coverage(str(root_b), age_filter, folder_ignore_patterns=f_ignores)
        assert cov_a["eligible_files"] == 1 and cov_b["eligible_files"] == 1

        footprint = analyze_storage_footprint([str(root_a), str(root_b)], age_filter, folder_ignore_patterns=f_ignores)
        assert footprint["eligible_files"] == 2 and footprint["filtered_files"] == 2

        dup_rep = scan_duplicate_files([str(root_a), str(root_b)], age_filter, folder_ignore_patterns=f_ignores)
        assert dup_rep["scanned_files"] == 2 and dup_rep["total_groups"] == 1

        out_zip = Path(tmp) / "dl.zip"
        zip_res = create_folder_archive(str(root_a), str(out_zip), file_filter=age_filter, folder_ignore_patterns=f_ignores)
        assert zip_res["files_added"] == 1
        with zipfile.ZipFile(out_zip, "r") as zf:
            assert zf.namelist() == ["Downloads/fresh.txt"]

        sink = Sink()
        fw = FolderWatcher(
            [sink],
            [],
            lambda *_: None,
            stability_enabled=False,
            file_filter=age_filter,
            folder_path=str(root_a),
            folder_ignore_patterns=f_ignores,
        )
        fw.on_created(type("E", (), {"is_directory": False, "src_path": str(iso_dl)})())
        fw.on_created(type("E", (), {"is_directory": False, "src_path": str(fresh_doc)})())
        time.sleep(0.1)
        assert sink.items == [str(fresh_doc)]


def test_v515_drive_mirroring_and_auto_retry():
    assert VERSION.startswith("v5.")

    with tempfile.TemporaryDirectory() as tmp:
        root_photos = Path(tmp) / "Photos"
        nested = root_photos / "2026" / "Trips"
        nested.mkdir(parents=True)
        img = nested / "beach.jpg"
        img.write_bytes(b"imgdata")

        # 1. Drive relative folder tree computation
        assert compute_drive_relative_dirs(str(img), [str(root_photos)]) == ["Photos", "2026", "Trips"]
        assert compute_drive_relative_dirs(str(root_photos / "top.jpg"), [str(root_photos)]) == ["Photos"]
        assert compute_drive_relative_dirs(str(img), [str(Path(tmp) / "Other")]) == []

        # 2. GoogleDriveClient.ensure_folder_path with mock Drive service & caching
        created_calls = []
        list_calls = []
        existing = {("root_id", "Photos"): "id_photos"}

        class _MockExec:
            def __init__(self, payload):
                self._payload = payload

            def execute(self):
                return self._payload

        class _MockFiles:
            def list(self, **kwargs):
                q = kwargs.get("q", "")
                list_calls.append(q)
                for (parent, name), fid in existing.items():
                    if f"name = '{name}'" in q and f"'{parent}' in parents" in q:
                        return _MockExec({"files": [{"id": fid, "name": name}]})
                return _MockExec({"files": []})

            def create(self, **kwargs):
                body = kwargs.get("body", {})
                name = body.get("name", "")
                parents = body.get("parents", ["root"])
                fid = f"created_{len(created_calls) + 1}_{name}"
                created_calls.append((parents[0], name, fid))
                existing[(parents[0], name)] = fid
                return _MockExec({"id": fid, "name": name})

        class _MockService:
            def files(self):
                return _MockFiles()

        client = GoogleDriveClient(str(Path(tmp) / "creds.json"), token_path=str(Path(tmp) / "tok.json"))
        client.service = _MockService()
        resolved_1 = client.ensure_folder_path(["Photos", "2026", "Trips"], root_folder_id="root_id")
        assert resolved_1 == "created_2_Trips"
        assert [c[1] for c in created_calls] == ["2026", "Trips"]  # Photos reused from existing

        # Second call hits cache with zero extra list/create API calls
        before_list = len(list_calls)
        before_create = len(created_calls)
        resolved_2 = client.ensure_folder_path(["Photos", "2026", "Trips"], root_folder_id="root_id")
        assert resolved_2 == resolved_1
        assert len(list_calls) == before_list and len(created_calls) == before_create

        # DriveUploader backward-compatible default vs mirror_folders=True
        cbs = {
            "log": lambda *_: None,
            "stat": lambda *_: None,
            "success": lambda *_: None,
            "skip": lambda *_: None,
        }
        du_def = DriveUploader(client, "root_id", cbs, history_path=str(Path(tmp) / "dh1.json"))
        assert du_def.mirror_folders is False and du_def.watch_folders == []
        du_mir = DriveUploader(
            client,
            "root_id",
            cbs,
            history_path=str(Path(tmp) / "dh2.json"),
            mirror_folders=True,
            watch_folders=[str(root_photos)],
        )
        assert du_mir.mirror_folders is True and du_mir.watch_folders == [str(root_photos)]

        # 3. Auto-retry failed uploads parsing, formatting, trigger & candidate collection
        assert parse_auto_retry_minutes(0) == 0
        assert parse_auto_retry_minutes("Off") == 0
        assert parse_auto_retry_minutes("15 min") == 15
        assert parse_auto_retry_minutes("1 hour") == 60
        assert parse_auto_retry_minutes("30m") == 30
        assert format_auto_retry_interval(0) == "Off"
        assert format_auto_retry_interval(15) == "15 min"
        assert format_auto_retry_interval(60) == "1 hour"

        assert should_auto_retry_failed(True, False, False, False, False, True, 15, 100.0, 2, now_ts=100.0 + 901) is True
        assert should_auto_retry_failed(True, False, False, False, False, True, 15, 100.0, 2, now_ts=100.0 + 300) is False
        assert should_auto_retry_failed(True, False, False, False, False, False, 15, 100.0, 2, now_ts=100.0 + 901) is False
        assert should_auto_retry_failed(True, False, False, True, False, True, 15, 100.0, 2, now_ts=100.0 + 901) is False
        assert should_auto_retry_failed(True, False, False, False, False, True, 15, 100.0, 0, now_ts=100.0 + 901) is False

        q_items = {
            f"Telegram::{img}": {"path": str(img), "destination": "Telegram", "status": "Error"},
            f"Google Drive::{tmp}/gone.txt": {"path": f"{tmp}/gone.txt", "destination": "Google Drive", "status": "Error"},
            "Telegram::ok.txt": {"path": "ok.txt", "destination": "Telegram", "status": "Completed"},
        }
        retryable = collect_retryable_failed_items(q_items, check_exists=True)
        assert len(retryable) == 1 and retryable[0]["path"] == str(img)

        # 4. Queue progress visual gauge, middle truncation & Diagnostics integration
        assert truncate_middle("short.pdf", 48) == "short.pdf"
        long_name = "quarterly_financial_report_2026_12_29_final_approved_signed_copy_v12.pdf"
        trunc = truncate_middle(long_name, 32)
        assert len(trunc) == 32 and "…" in trunc and trunc.endswith(".pdf") and trunc.startswith("quarterly")
        assert format_queue_progress_cell(None, "Uploading") == "—"
        assert format_queue_progress_cell(0.5, "Uploading") == "███░░░ 50%"
        assert format_queue_progress_cell(1.0, "Completed") == "██████ 100%"
        assert format_queue_progress_cell(0.0, "Waiting") == "0%"

        diag = evaluate_backup_readiness(
            watch_folders=[str(root_photos)],
            tg_enabled=True,
            tg_configured=True,
            running=True,
            auto_retry_failed_minutes=15,
        )
        eng_chk = [c for c in diag["checks"] if c["id"] == "queue_engine"]
        assert len(eng_chk) == 1 and "15 min" in eng_chk[0]["detail"]


def test_v516_updater_and_upload_grace_delay():
    assert VERSION.startswith("v5.")

    # 1. Version parsing & semver comparison
    assert parse_version_tuple("v5.16") == (5, 16)
    assert parse_version_tuple("5.16.1") == (5, 16, 1)
    assert is_newer_version("v5.17", "v5.16") is True
    assert is_newer_version("v5.16", "v5.16") is False
    assert is_newer_version("v5.15", "v5.16") is False
    assert is_newer_version("v5.16.1", "v5.16") is True
    assert is_newer_version("v6.0", "v5.99") is True

    # 2. SHA-256 parsing, verification & release payload parsing
    with tempfile.TemporaryDirectory() as tmp:
        exe_file = Path(tmp) / "TelegramBackup.exe"
        exe_file.write_bytes(b"MZ_FAKE_PE_BINARY_PAYLOAD")
        digest = compute_file_sha256(str(exe_file))
        parsed_sum = parse_sha256sums(f"{digest}  TelegramBackup.exe\n# comment\ninvalid line\n", "TelegramBackup.exe")
        assert parsed_sum == digest
        assert parse_sha256sums(f"{digest}  other.exe\n", "TelegramBackup.exe") is None
        assert verify_file_sha256(str(exe_file), digest) is True
        assert verify_file_sha256(str(exe_file), "0" * 64) is False

        payload = {
            "tag_name": "v5.17",
            "html_url": "https://github.com/collodev21/TelegramBackup/releases/tag/v5.17",
            "body": "### What's New\n- Faster uploads",
            "published_at": "2026-12-31T00:00:00Z",
            "zipball_url": "https://api.github.com/repos/collodev21/TelegramBackup/zipball/v5.17",
            "assets": [
                {"name": "TelegramBackup.exe", "browser_download_url": "https://example.com/TelegramBackup.exe", "size": 12345},
                {"name": "SHA256SUMS.txt", "browser_download_url": "https://example.com/SHA256SUMS.txt", "size": 99},
            ],
        }
        parsed = parse_release_payload(payload, current_version="v5.16")
        assert parsed["ok"] is True
        assert parsed["latest_version"] == "v5.17"
        assert parsed["update_available"] is True
        assert parsed["exe_url"] == "https://example.com/TelegramBackup.exe"
        assert parsed["checksum_url"] == "https://example.com/SHA256SUMS.txt"

        # 3. Settings backup snapshot preserves config without altering original
        cfg_file = Path(tmp) / ".tgbackup_v3_config.json"
        cfg_file.write_text('{"token": "secret", "theme": "dark"}', encoding="utf-8")
        snap_path = backup_user_settings(str(tmp))
        assert snap_path and Path(snap_path).is_file()
        assert Path(snap_path).read_text(encoding="utf-8") == cfg_file.read_text(encoding="utf-8")

        # 4. Source zip safe whitelist extraction (rejects traversal & preserves user files)
        assert is_allowed_source_relpath("telegram_backup_v3.py") is True
        assert is_allowed_source_relpath("updater.py") is True
        assert is_allowed_source_relpath("assets/app_icon.ico") is True
        assert is_allowed_source_relpath(".git/config") is False
        assert is_allowed_source_relpath(".tgbackup_v3_config.json") is False
        assert is_allowed_source_relpath("../evil.py") is False

        app_dir = Path(tmp) / "app"
        app_dir.mkdir()
        (app_dir / "telegram_backup_v3.py").write_text("# old", encoding="utf-8")
        user_cfg = app_dir / ".tgbackup_v3_config.json"
        user_cfg.write_text('{"keep": true}', encoding="utf-8")

        zip_path = Path(tmp) / "update.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("TelegramBackup-main/telegram_backup_v3.py", "# new v5.17")
            zf.writestr("TelegramBackup-main/updater.py", "# updater")
            zf.writestr("TelegramBackup-main/.tgbackup_v3_config.json", '{"overwrite": true}')
            zf.writestr("TelegramBackup-main/../escape.txt", "bad")
            zf.writestr("TelegramBackup-main/.git/HEAD", "ref: main")

        updated = apply_source_zip_update(str(zip_path), str(app_dir))
        assert "telegram_backup_v3.py" in updated and "updater.py" in updated
        assert (app_dir / "telegram_backup_v3.py").read_text(encoding="utf-8") == "# new v5.17"
        assert user_cfg.read_text(encoding="utf-8") == '{"keep": true}'
        assert not (Path(tmp) / "escape.txt").exists()
        assert not (app_dir / ".git").exists()

        # 5. Windows EXE post-exit swap script generation
        script = build_windows_exe_swap_script(
            current_exe=r"C:\Apps\TelegramBackup.exe",
            staged_exe=r"C:\Temp\TelegramBackup.new.exe",
            pid=4242,
        )
        assert "4242" in script and "TelegramBackup.exe" in script and "TelegramBackup.exe.old" in script

        # 6. Upload Grace Delay helpers & FolderWatcher rename/edit behavior
        assert DEFAULT_UPLOAD_DELAY_SECONDS == 180
        assert parse_upload_delay_seconds("Off (Instant)") == 0
        assert parse_upload_delay_seconds("30 sec") == 30
        assert parse_upload_delay_seconds("3 min") == 180
        assert parse_upload_delay_seconds("5 min") == 300
        assert parse_upload_delay_seconds("5m") == 300
        assert format_upload_delay(0) == "Off (Instant)"
        assert format_upload_delay(180) == "3 min"
        assert format_upload_delay(300) == "5 min"
        assert format_upload_delay_compact(0) == "Off"
        assert format_upload_delay_compact(30) == "30s"
        assert format_upload_delay_compact(180) == "3m"

        # Test: renaming a file during grace period cancels the old name & uploads only the renamed file
        watch_dir = Path(tmp) / "watched"
        watch_dir.mkdir()
        orig = watch_dir / "New Document.txt"
        renamed = watch_dir / "Final Report.txt"
        orig.write_text("draft", encoding="utf-8")

        sink = Sink()
        stop_ev = threading.Event()
        fw = FolderWatcher(
            [sink],
            [],
            lambda *_: None,
            stability_enabled=False,
            upload_delay=0.35,
            stop_event=stop_ev,
        )
        fw.on_created(type("E", (), {"is_directory": False, "src_path": str(orig)})())
        time.sleep(0.1)
        assert sink.items == []  # still waiting in grace period, not locked/uploaded yet!
        orig.rename(renamed)
        fw.on_moved(type("E", (), {"is_directory": False, "src_path": str(orig), "dest_path": str(renamed)})())
        time.sleep(0.55)
        assert sink.items == [str(renamed)]  # old name never enqueued, renamed file uploaded cleanly!

        # Test: stop_event cancels pending grace-period waits immediately
        sink2 = Sink()
        stop_ev2 = threading.Event()
        fw2 = FolderWatcher(
            [sink2],
            [],
            lambda *_: None,
            stability_enabled=False,
            upload_delay=10.0,
            stop_event=stop_ev2,
        )
        f3 = watch_dir / "cancelled.txt"
        f3.write_text("hello", encoding="utf-8")
        fw2.on_created(type("E", (), {"is_directory": False, "src_path": str(f3)})())
        time.sleep(0.08)
        stop_ev2.set()
        time.sleep(0.15)
        assert sink2.items == []


def test_v517_eco_sleep_cycle_and_performance_optimizations():
    assert VERSION.startswith("v5.")
    assert DEFAULT_ECO_WAKE_MINUTES == 30
    assert DEFAULT_ECO_ACTIVE_LIMIT_MINUTES == 2

    # 1. Eco wake & active limit parsers / formatters
    assert parse_eco_wake_minutes("15 min") == 15
    assert parse_eco_wake_minutes("30 min") == 30
    assert parse_eco_wake_minutes("1 hour") == 60
    assert parse_eco_wake_minutes("2 hours") == 120
    assert parse_eco_wake_minutes(1) == 5  # clamped >= 5m
    assert format_eco_wake_interval(30) == "30 min"
    assert format_eco_wake_interval(60) == "1 hour"
    assert format_eco_wake_interval(120) == "2 hours"

    assert parse_eco_active_minutes("1 min") == 1
    assert parse_eco_active_minutes("2 min") == 2
    assert parse_eco_active_minutes("Unlimited") == 0
    assert parse_eco_active_minutes("0") == 0
    assert format_eco_active_limit(0) == "Unlimited"
    assert format_eco_active_limit(2) == "2 min"
    assert format_eco_countdown(102) == "1m 42s"
    assert format_eco_countdown(1800) == "30m"

    # 2. Pure Eco sleep-cycle state machine & 2-min hard cap
    off_ev = evaluate_eco_cycle_state(False, "sleeping", 30, 2, now_ts=1000.0)
    assert off_ev["enabled"] is False and off_ev["state"] == "real_time"

    sync_early = evaluate_eco_cycle_state(
        True, "syncing", 30, 2,
        cycle_started_at=1000.0, active_queue_count=3, scan_in_progress=False, now_ts=1050.0,
    )
    assert sync_early["active_cap_reached"] is False
    assert sync_early["should_sleep_idle"] is False
    assert abs(sync_early["active_remaining_seconds"] - 70.0) < 1e-6

    sync_capped = evaluate_eco_cycle_state(
        True, "syncing", 30, 2,
        cycle_started_at=1000.0, active_queue_count=5, scan_in_progress=True, now_ts=1120.5,
    )
    assert sync_capped["active_cap_reached"] is True

    sync_idle = evaluate_eco_cycle_state(
        True, "syncing", 30, 2,
        cycle_started_at=1000.0, active_queue_count=0, scan_in_progress=False, now_ts=1015.0,
    )
    assert sync_idle["should_sleep_idle"] is True

    slp_wait = evaluate_eco_cycle_state(True, "sleeping", 30, 2, next_wake_at=2800.0, now_ts=1000.0)
    assert slp_wait["should_wake"] is False and slp_wait["sleep_remaining_seconds"] == 1800.0
    slp_wake = evaluate_eco_cycle_state(True, "sleeping", 30, 2, next_wake_at=2800.0, now_ts=2801.0)
    assert slp_wake["should_wake"] is True

    # 3. 45s debounced HistoryStore & compact Drive history saves + stale .tmp cleanup
    with tempfile.TemporaryDirectory() as tmp:
        hs = HistoryStore(str(Path(tmp) / "tg_hist.json"))
        assert hs.debounce_seconds == 45.0
        assert DriveUploader.HISTORY_DEBOUNCE_SECONDS == 45.0

        gd_path = str(Path(tmp) / "gd_hist.json")
        sample = {"b::1::2", "a::3::4"}
        _save_drive_history(sample, gd_path)
        raw_txt = Path(gd_path).read_text(encoding="utf-8")
        assert "\n" not in raw_txt  # compact JSON avoids 130k-line indent overhead
        assert _load_drive_history(gd_path) == sample

        real_hist = Path(tmp) / ".tgbackup_v3_history.json"
        real_hist.write_text("[]", encoding="utf-8")
        stale_tmp = Path(tmp) / ".tgbackup_v3_history.json.tmp.9999.1"
        fresh_tmp = Path(tmp) / ".tgbackup_v3_history.json.tmp.9999.2"
        stale_tmp.write_text("partial", encoding="utf-8")
        fresh_tmp.write_text("partial", encoding="utf-8")
        old_ts = time.time() - 48 * 3600
        os.utime(stale_tmp, (old_ts, old_ts))
        removed = cleanup_stale_history_tmps(tmp, max_age_hours=24.0)
        assert removed == 1
        assert real_hist.exists() and not stale_tmp.exists() and fresh_tmp.exists()

        # 4. Safe memory trim, RAM counter & Eco readiness diagnostics
        trim_process_memory(collect_gc=True)
        assert get_process_memory_mb() >= 0.0
        diag = evaluate_backup_readiness(
            watch_folders=[tmp],
            tg_enabled=True,
            tg_configured=True,
            running=True,
            eco_mode_enabled=True,
            eco_state="sleeping",
            eco_wake_minutes=30,
            eco_active_limit_minutes=2,
        )
        eng_chk = [c for c in diag["checks"] if c["id"] == "queue_engine"]
        assert len(eng_chk) == 1 and "Eco Sleep" in eng_chk[0]["detail"] and "30m" in eng_chk[0]["detail"]


def test_v518_reliable_exe_swap_and_update_receipt():
    assert VERSION.startswith("v5.")

    with tempfile.TemporaryDirectory() as tmp:
        # 1. Post-update proof receipt write / consume / verify & mismatch detection
        rcpt = str(Path(tmp) / ".tgbackup_last_update.json")
        write_update_receipt("v5.16", "v5.18", mode="exe", sha256="abcdef1234567890", receipt_path=rcpt)
        res_ok = consume_update_receipt("v5.18", receipt_path=rcpt)
        assert res_ok is not None and res_ok["verified"] is True
        assert res_ok["from_version"] == "v5.16" and res_ok["sha256"] == "abcdef1234567890"
        assert consume_update_receipt("v5.18", receipt_path=rcpt) is None  # consumed once

        write_update_receipt("v5.16", "v5.18", mode="exe", receipt_path=rcpt)
        res_fail = consume_update_receipt("v5.16", receipt_path=rcpt)
        assert res_fail is not None and res_fail["verified"] is False

        # 2. Cleanup leftover .old backup binary
        fake_exe = Path(tmp) / "TelegramBackup.exe"
        fake_old = Path(tmp) / "TelegramBackup.exe.old"
        fake_exe.write_bytes(b"MZNEW")
        fake_old.write_bytes(b"MZOLD")
        assert cleanup_old_exe_backup(str(fake_exe)) is True
        assert not fake_old.exists() and fake_exe.exists()

        # 3. PowerShell & CMD swap scripts wait for BOTH child + parent PID, clear _MEIPASS2, strip --minimized
        ps1_script = build_windows_exe_swap_ps1(
            current_exe=str(fake_exe),
            staged_exe=str(Path(tmp) / "staged.exe"),
            pid=1111,
            parent_pid=2222,
            extra_args=["--minimized"],
            log_path=str(Path(tmp) / "update.log"),
        )
        assert "Get-Process -Id $wpid" in ps1_script
        assert "1111, 2222" in ps1_script
        assert "'_MEIPASS2'" in ps1_script
        assert "--minimized" not in ps1_script and "--post-update" in ps1_script

        script = build_windows_exe_swap_script(
            current_exe=str(fake_exe),
            staged_exe=str(Path(tmp) / "staged.exe"),
            pid=1111,
            parent_pid=2222,
            extra_args=["--minimized"],
            log_path=str(Path(tmp) / "update.log"),
        )
        assert "timeout " not in script.lower()
        assert "ping -n 2 127.0.0.1" in script
        assert "PID eq 1111" in script and "PID eq 2222" in script
        assert 'set "_MEIPASS2="' in script
        assert "--minimized" not in script and "--post-update" in script

        # 4. Live Windows detached execution proof: test BOTH PowerShell primary AND CMD fallback
        if sys.platform == "win32":
            for prefer_ps in (True, False):
                sub_name = "ps1_run" if prefer_ps else "cmd_run"
                target_dir = Path(tmp) / sub_name / "installed"
                stage_dir = Path(tmp) / sub_name / "stage"
                target_dir.mkdir(parents=True)
                stage_dir.mkdir(parents=True)
                target_bin = target_dir / "dummy_app.cmd"
                staged_bin = stage_dir / "dummy_new.cmd"
                marker_out = target_dir / "relaunched.txt"
                target_bin.write_text("@echo OLD\r\n", encoding="utf-8")
                staged_bin.write_text(f'@echo NEW_RAN %* > "{marker_out}"\r\n@exit /b 0\r\n', encoding="utf-8")

                meta = launch_windows_exe_swap(
                    current_exe=str(target_bin),
                    staged_exe=str(staged_bin),
                    pid=999999,
                    parent_pid=999998,
                    staging_dir=str(stage_dir),
                    prefer_powershell=prefer_ps,
                )
                assert meta["engine"] == ("powershell" if prefer_ps else "cmd")
                log_out = Path(meta["log_path"])
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline and not marker_out.is_file():
                    time.sleep(0.25)
                assert marker_out.is_file(), (
                    f"Swap ({meta['engine']}) did not relaunch target! "
                    f"Log: {log_out.read_text(encoding='utf-8', errors='replace') if log_out.exists() else 'missing'}"
                )
                marker_txt = marker_out.read_text(encoding="utf-8")
                assert "NEW_RAN" in marker_txt
                assert "--post-update" in marker_txt
                assert "NEW_RAN" in target_bin.read_text(encoding="utf-8")
                assert not staged_bin.exists()
            # Brief pause so background swapper scripts finish self-cleanup before tmpdir removal
            time.sleep(4.5)


def test_v519_power_guard_daily_digest_and_grace_flush():
    assert VERSION.startswith("v5.")

    # 1. Power Guard parser, formatter & Win32 status probe
    assert len(POWER_GUARD_CHOICES) >= 5
    assert parse_power_guard_mode("Off (Run Always)") == "off"
    assert parse_power_guard_mode("Pause Anytime on Battery") == "any_battery"
    assert parse_power_guard_mode("Pause Below 30% Battery") == "below_30"
    assert parse_power_guard_mode("battery_saver") == "battery_saver"
    assert format_power_guard_mode("below_20") == "Pause Below 20% Battery"

    hw_pwr = get_windows_power_status()
    assert isinstance(hw_pwr, dict) and "on_ac" in hw_pwr and "on_battery" in hw_pwr

    bat_42 = {"supported": True, "on_ac": False, "on_battery": True, "has_battery": True, "battery_pct": 42, "battery_saver": False}
    bat_18_saver = {"supported": True, "on_ac": False, "on_battery": True, "has_battery": True, "battery_pct": 18, "battery_saver": True}
    ac_100 = {"supported": True, "on_ac": True, "on_battery": False, "has_battery": True, "battery_pct": 100, "battery_saver": False}

    assert evaluate_power_guard("off", bat_42)["paused"] is False
    assert evaluate_power_guard("any_battery", bat_42)["paused"] is True
    assert evaluate_power_guard("any_battery", ac_100)["paused"] is False
    assert evaluate_power_guard("below_50", bat_42)["paused"] is True
    assert evaluate_power_guard("below_30", bat_42)["paused"] is False
    assert evaluate_power_guard("below_20", bat_18_saver)["paused"] is True
    assert evaluate_power_guard("battery_saver", bat_18_saver)["paused"] is True
    # Daily override bypasses battery pause cleanly until next day
    ov = evaluate_power_guard("any_battery", bat_42, overridden_date="2027-01-01", today_str="2027-01-01")
    assert ov["overridden"] is True and ov["paused"] is False

    # Diagnostics integrates power guard warning + override_power action
    with tempfile.TemporaryDirectory() as tmp:
        diag = evaluate_backup_readiness(
            watch_folders=[tmp],
            tg_enabled=True,
            tg_configured=True,
            running=True,
            power_guard_mode="any_battery",
            power_status=bat_42,
        )
        pwr_chk = [c for c in diag["checks"] if c["id"] == "power_guard"]
        assert len(pwr_chk) == 1 and pwr_chk[0]["status"] == "warn" and pwr_chk[0]["action"] == "override_power"

        # 2. Scheduled Daily Telegram Backup Digest scheduler & HTML-safe message builder
        fri = datetime(2027, 1, 1, 21, 35)  # Friday
        sat = datetime(2027, 1, 2, 21, 35)  # Saturday
        assert DAILY_DIGEST_DEFAULT_TIME == "21:30"
        assert should_send_daily_digest(True, "21:30", last_sent_date=None, now_dt=fri) is True
        assert should_send_daily_digest(True, "21:30", last_sent_date="2027-01-01", now_dt=fri) is False
        assert should_send_daily_digest(True, "21:30", last_sent_date=None, now_dt=sat, weekdays_only=True) is False
        assert should_send_daily_digest(True, "21:30", last_sent_date=None, now_dt=datetime(2027, 1, 1, 20, 0)) is False

        snap = {
            "data": {
                "today": {"count": 12, "bytes": 5 * 1024 * 1024},
                "session": {"count": 12, "bytes": 5 * 1024 * 1024},
                "all_time": {"count": 120, "bytes": 50 * 1024 * 1024},
            },
            "skipped": 2,
            "errors": 1,
        }
        msg = build_telegram_digest_message(
            snap,
            machine_id="PC<TEST>&1",
            version="v5.19",
            active_folders=3,
            total_folders=4,
            coverage_pct=97.0,
            queue_pending=4,
            queue_errors=1,
            destinations="Telegram + Google Drive",
            health="Attention",
            power_note="Eco (30m/2m) • 🔌 AC",
            now_dt=fri,
        )
        assert "TelegramBackup v5.19" in msg
        assert "PC&lt;TEST&gt;&amp;1" in msg
        assert "12 file(s)" in msg and "(5.0" in msg
        assert "Coverage: <b>97%</b>" in msg
        assert "Eco (30m/2m)" in msg

        # 3. Live FolderWatcher pending_delay_snapshot() & flush_pending_delays()
        wdir = Path(tmp) / "grace_live"
        wdir.mkdir()
        gf = wdir / "fresh_note.txt"
        gf.write_text("hello", encoding="utf-8")
        sink = Sink()
        stop_ev = threading.Event()
        fw = FolderWatcher(
            [sink],
            [],
            lambda *_: None,
            stability_enabled=False,
            upload_delay=30.0,
            stop_event=stop_ev,
        )
        fw.on_created(type("E", (), {"is_directory": False, "src_path": str(gf)})())
        time.sleep(0.15)
        snap_wait = fw.pending_delay_snapshot()
        assert len(snap_wait) == 1 and snap_wait[0][0] == str(gf) and snap_wait[0][1] > 20.0
        assert sink.items == []
        flushed = fw.flush_pending_delays()
        assert flushed == 1
        assert sink.event.wait(2.5)
        assert sink.items == [str(gf)]
        stop_ev.set()


def test_v520_snapshots_recovery_vault_disk_guard_and_folder_filter():
    assert VERSION == "v5.20"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg_file = root / ".tgbackup_v3_config.json"
        hist_file = root / ".tgbackup_v3_history.json"
        gd_hist_file = root / ".tgbackup_v3_drive_history.json"
        stats_file = root / ".tgbackup_v4_stats.json"

        # 1. Secret redaction & rolling 5-slot config snapshot rotation
        cfg_v1 = {"token": "123:SECRET_BOT", "chat_id": "-100999", "drive_credentials": "C:/cred.json", "watch_folders": ["C:/A"], "theme": "dark"}
        red = redact_config_secrets(cfg_v1)
        assert red["token"] == "***REDACTED***" and red["chat_id"] == "***REDACTED***"
        assert red["drive_credentials"] == "***REDACTED***" and cfg_v1["token"] == "123:SECRET_BOT"

        cfg_file.write_text(json.dumps(cfg_v1), encoding="utf-8")
        bak1 = rotate_config_snapshot(str(cfg_file), max_slots=3)
        assert bak1 is not None and bak1.endswith(".bak1")
        cfg_v2 = {**cfg_v1, "watch_folders": ["C:/A", "C:/B"], "theme": "light"}
        cfg_file.write_text(json.dumps(cfg_v2), encoding="utf-8")
        rotate_config_snapshot(str(cfg_file), max_slots=3)
        cfg_v3 = {**cfg_v2, "watch_folders": ["C:/A", "C:/B", "C:/C"]}
        cfg_file.write_text(json.dumps(cfg_v3), encoding="utf-8")

        snaps = list_config_snapshots(str(cfg_file), max_slots=3)
        assert len(snaps) == 2
        assert snaps[0]["slot"] == 1 and snaps[0]["folders_count"] == 2 and snaps[0]["theme"] == "light"
        assert snaps[1]["slot"] == 2 and snaps[1]["folders_count"] == 1 and snaps[1]["theme"] == "dark"

        # 2. Portable Vault Recovery Bundle (.zip) with redacted default & explicit include_secrets
        hist_file.write_text(json.dumps(["a::123"]), encoding="utf-8")
        gd_hist_file.write_text(json.dumps(["a::1::2"]), encoding="utf-8")
        stats_file.write_text(json.dumps({"today": {"uploaded": 1}}), encoding="utf-8")

        vault_safe = root / "vault_safe.zip"
        res_safe = create_recovery_bundle(
            str(vault_safe),
            config_dict=cfg_v3,
            history_path=str(hist_file),
            drive_history_path=str(gd_hist_file),
            stats_path=str(stats_file),
            include_secrets=False,
        )
        assert res_safe["secrets_included"] is False and "telegram_history.json" in res_safe["files_included"]
        insp_safe = inspect_recovery_bundle(str(vault_safe))
        assert insp_safe["folders_count"] == 3 and insp_safe["secrets_included"] is False
        with zipfile.ZipFile(vault_safe, "r") as zf:
            packed_cfg = json.loads(zf.read("config.json").decode("utf-8"))
            assert packed_cfg["token"] == "***REDACTED***"

        vault_priv = root / "vault_priv.zip"
        create_recovery_bundle(
            str(vault_priv),
            config_dict=cfg_v3,
            history_path=str(hist_file),
            include_secrets=True,
        )
        with zipfile.ZipFile(vault_priv, "r") as zf:
            priv_cfg = json.loads(zf.read("config.json").decode("utf-8"))
            assert priv_cfg["token"] == "123:SECRET_BOT"

        # 3. Staging & OS Drive Low-Disk-Space Guard
        assert DEFAULT_MIN_FREE_DISK_MB == 500
        assert parse_min_free_disk_mb("Off") == 0
        assert parse_min_free_disk_mb("500 MB") == 500
        assert parse_min_free_disk_mb("2 GB") == 2048
        assert format_min_free_disk_mb(2048) == "2 GB"
        assert format_min_free_disk_mb(0) == "Off"
        assert get_disk_free_mb(str(root / "nonexistent_subdir")) > 0.0
        assert evaluate_disk_space_guard(320.0, 500)["low"] is True
        assert evaluate_disk_space_guard(1500.0, 500)["low"] is False
        assert evaluate_disk_space_guard(10.0, 0)["low"] is False

        watch_dir = root / "watched"
        watch_dir.mkdir()
        diag_low = evaluate_backup_readiness(
            watch_folders=[str(watch_dir)],
            tg_enabled=True,
            tg_configured=True,
            running=True,
            min_free_disk_mb=500,
            disk_free_mb=120.0,
        )
        d_chk = [c for c in diag_low["checks"] if c["id"] == "disk_space"]
        assert len(d_chk) == 1 and d_chk[0]["status"] == "warn" and d_chk[0]["action"] == "open_settings"

        # 4. Backup Sources search, status filter & sorting
        f_a = str(root / "Alpha")
        f_b = str(root / "Beta")
        f_m = str(root / "MissingDrive")
        os.makedirs(f_a)
        os.makedirs(f_b)
        folders = [f_b, f_m, f_a]
        paused = {f_b}
        covs = {f_a: {"pending_files": 9}, f_b: {"pending_files": 1}, f_m: {"pending_files": 0}}
        counts = {f_a: 25, f_b: 120, f_m: 0}

        assert filter_watch_folders(folders, paused, covs, status_filter="Active") == [f_a]
        assert filter_watch_folders(folders, paused, covs, status_filter="Paused") == [f_b]
        assert filter_watch_folders(folders, paused, covs, status_filter="Pending") == [f_b, f_a]
        assert filter_watch_folders(folders, paused, covs, status_filter="Missing") == [f_m]
        assert filter_watch_folders(folders, paused, covs, query="alph") == [f_a]
        assert sort_watch_folders(folders, counts, covs, sort_mode="Pending First") == [f_a, f_b, f_m]
        assert sort_watch_folders(folders, counts, covs, sort_mode="Most Files") == [f_b, f_a, f_m]
        assert sort_watch_folders(folders, counts, covs, sort_mode="A–Z") == [f_a, f_b, f_m]


if __name__ == "__main__":
    test_bandwidth_and_streaming_progress()
    test_drive_uploader_on_speed_fix_and_adaptive_chunks()
    test_smart_ignore_size_and_watcher_events()
    test_scandir_and_atomic_debounced_history()
    test_html_caption_quiet_hours_csv_and_config_io()
    test_v51_eta_queue_filter_and_history_reset()
    test_v52_dry_run_preview_filter_explain_and_auto_rescan()
    test_v53_category_analytics_queue_sort_and_diagnostics()
    test_v54_ignore_presets_dir_pruning_history_inspector_and_queue_csv()
    test_v55_custom_extensions_folder_coverage_and_dest_filter()
    test_v56_destination_analytics_and_history_audit()
    test_v57_pending_explorer_and_readiness_diagnostics()
    test_v58_duplicate_scanner_and_caption_templates()
    test_v59_folder_routing_storage_analyzer_and_palette()
    test_v510_modified_detector_and_daily_schedule()
    test_v511_priority_queue_recent_transfers_and_audit_report()
    test_v512_daily_quota_and_filtered_archive()
    test_v513_large_file_split_and_timed_snooze()
    test_v514_folder_rules_topic_routing_and_file_age()
    test_v515_drive_mirroring_and_auto_retry()
    test_v516_updater_and_upload_grace_delay()
    test_v517_eco_sleep_cycle_and_performance_optimizations()
    test_v518_reliable_exe_swap_and_update_receipt()
    test_v519_power_guard_daily_digest_and_grace_flush()
    test_v520_snapshots_recovery_vault_disk_guard_and_folder_filter()
    print("core tests passed")
