import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Keep the test isolated from any real user configuration on both Windows & Linux.
_tmp_home = tempfile.mkdtemp(prefix="telegrambackup-test-home-")
os.environ["HOME"] = _tmp_home
os.environ["USERPROFILE"] = _tmp_home
os.environ["TELEGRAMBACKUP_NO_AUTO_UPDATE_CHECK"] = "1"

from telegram_backup_v3 import App

app = App()


_test_error = None


def _exercise_dashboard():
    global _test_error
    try:
        app.cur_step = 8
        for i in range(8):
            app.step_done[i] = True
        app._build_sidebar()
        for tab in ("main", "folders", "destinations", "filetypes", "activity", "stats", "settings"):
            app._switch_tab(tab)
            app.update_idletasks()
        # Exercise Dashboard quick speed cycler & dynamic status card
        app._switch_tab("main")
        app.update_idletasks()
        assert hasattr(app, "_dash_status_card") and app._dash_status_card.winfo_exists()
        assert hasattr(app, "_dash_tools_bar") and app._dash_tools_bar.winfo_exists()
        assert hasattr(app, "_dash_cov_bar") and app._dash_cov_bar.winfo_exists()
        assert hasattr(app, "_dash_log_err_btn") and app._dash_log_err_btn.winfo_exists()
        app._toggle_dash_log_errors()
        assert app._dash_log_errors_only.get() is True
        app._toggle_dash_log_errors()
        assert app._dash_log_errors_only.get() is False
        # Verify window size never flickers/grows when active upload filenames change length
        app.update()
        w0, h0 = app.winfo_width(), app.winfo_height()
        long_up = "C:/tmp/" + ("very_long_filename_" * 10) + "final_report.pdf"
        app._queue_item_ui(long_up, "Telegram", "Uploading", 0.42, 0, "Uploading (42%)")
        app._set_status_ui("Telegram 42%: " + ("very_long_filename_" * 10) + "final_report.pdf")
        app.update_idletasks()
        assert app.winfo_width() == w0 and app.winfo_height() == h0
        assert len(app.v_current.get()) <= 48 and app.v_current.get().endswith("report.pdf")
        assert len(app.v_status.get()) <= 50
        app._queue_item_ui(long_up, "Telegram", "Completed", 1.0, 0, "Uploaded to Telegram")
        app._set_status_ui("Watching…")
        app.update_idletasks()
        assert app.winfo_width() == w0 and app.winfo_height() == h0
        app.queue_items.pop(f"Telegram::{long_up}", None)
        app.queue_order = [k for k in app.queue_order if k != f"Telegram::{long_up}"]
        app._cycle_quick_speed()
        assert app.v_limit_label.get() == "512 KB/s"
        assert app.v_limit_badge.get() == "Limit: 512 KB/s"
        # Exercise File Filters Quick Ignore Presets + Custom Extensions + Live Filter Rule Tester
        app._switch_tab("filetypes")
        app._add_ignore_preset("Dev Artifacts")
        app.v_all_files.set(False)
        app._tog_dash()
        app.v_custom_exts.set(".md, .psd")
        app.update_idletasks()
        assert ".md" in app._get_exts() and ".psd" in app._get_exts()
        app._filter_test_input.set("readme.md")
        app.update_idletasks()
        assert "Included" in app._filter_test_result_lbl.cget("text")
        app.v_all_files.set(True)
        app._tog_dash()
        app._filter_test_input.set("node_modules/pkg/index.js")
        app.update_idletasks()
        assert "Excluded" in app._filter_test_result_lbl.cget("text")
        app._filter_test_input.set("~$draft.docx")
        app.update_idletasks()
        assert "Excluded" in app._filter_test_result_lbl.cget("text")
        app._set_max_age_preset(30)
        assert app.v_max_age_days.get() == "30"
        assert app._build_file_filter().max_age_days == 30
        app._set_max_age_preset(0)
        assert app.v_max_age_days.get() == "0"
        # Exercise Backup Sources folder coverage bars & Pending Explorer
        with tempfile.TemporaryDirectory() as folder_tmp:
            sample_pending = Path(folder_tmp) / "pending_doc.txt"
            sample_pending.write_text("hello", encoding="utf-8")
            app.watch_folders = [folder_tmp]
            app.folder_counts[folder_tmp] = 4
            app.folder_coverage[folder_tmp] = {
                "total_files": 4, "eligible_files": 4, "backed_up_files": 3,
                "pending_files": 1, "pending_bytes": 1024, "coverage_pct": 75.0,
            }
            app._switch_tab("folders")
            app.update_idletasks()
            app._open_pending_explorer([folder_tmp], title="Test Pending")
            app.update_idletasks()
            pdlg = getattr(app, "_last_pending_dlg", None)
            assert pdlg is not None and pdlg.winfo_exists()
            pdlg._pending_state["res"] = {
                "items": [{
                    "path": str(sample_pending),
                    "name": "pending_doc.txt",
                    "folder": folder_tmp,
                    "size": 5,
                    "category": "📄 Documents",
                    "missing_tg": True,
                    "missing_gd": False,
                    "oversized_tg": False,
                    "dest_label": "Telegram",
                }],
                "total_pending": 1,
                "total_bytes": 5,
                "oversized_tg": 0,
                "truncated": False,
            }
            pdlg._pending_populate()
            app.update_idletasks()
            assert len(pdlg._pending_tree.get_children()) == 1
            pdlg._pending_search_var.set("no_match_xyz")
            app.update_idletasks()
            assert len(pdlg._pending_tree.get_children()) == 0
            pdlg.destroy()
            # Exercise Duplicate Files Finder dialog & search filter
            app._open_duplicate_finder([folder_tmp])
            app.update_idletasks()
            dupdlg = getattr(app, "_last_dup_dlg", None)
            assert dupdlg is not None and dupdlg.winfo_exists()
            dupdlg._dup_render({
                "groups": [{
                    "hash": "deadbeef12345678",
                    "size": 2048,
                    "count": 2,
                    "wasted_bytes": 2048,
                    "paths": [
                        {"path": str(sample_pending), "name": "pending_doc.txt", "folder": folder_tmp, "in_tg": True, "in_gd": False},
                        {"path": str(Path(folder_tmp) / "copy_doc.txt"), "name": "copy_doc.txt", "folder": folder_tmp, "in_tg": False, "in_gd": False},
                    ],
                }],
                "total_groups": 1,
                "total_duplicate_files": 1,
                "total_wasted_bytes": 2048,
                "scanned_files": 4,
                "truncated": False,
                "cancelled": False,
            })
            app.update_idletasks()
            assert len(dupdlg._dup_tree.get_children()) == 1
            dupdlg._dup_search_var.set("copy_doc")
            app.update_idletasks()
            assert len(dupdlg._dup_tree.get_children()) == 1
            dupdlg._dup_search_var.set("nomatch_xyz")
            app.update_idletasks()
            assert len(dupdlg._dup_tree.get_children()) == 0
            dupdlg.destroy()
            # Exercise per-folder destination routing, Folder Rules modal & Storage Footprint Analyzer dialog
            app._cycle_folder_dest(folder_tmp)
            assert app.folder_destinations.get(folder_tmp) == "telegram"
            app._open_folder_rules(folder_tmp)
            app.update_idletasks()
            frdlg = getattr(app, "_last_folder_rules_dlg", None)
            assert frdlg is not None and frdlg.winfo_exists()
            frdlg._rules_dest_var.set("both")
            frdlg._rules_tid_var.set("https://t.me/c/123456/42")
            frdlg._rules_ign_var.set("*.iso, temp/*")
            frdlg._rules_save()
            app.update_idletasks()
            assert app.folder_threads.get(folder_tmp) == "42"
            assert app.folder_ignore_patterns.get(folder_tmp) == ["*.iso", "temp/*"]
            assert folder_tmp not in app.folder_destinations
            app._open_storage_analyzer([folder_tmp])
            app.update_idletasks()
            stdlg = getattr(app, "_last_storage_dlg", None)
            assert stdlg is not None and stdlg.winfo_exists()
            stdlg._storage_render({
                "total_files": 2,
                "total_bytes": 60 * 1024 * 1024,
                "eligible_files": 2,
                "eligible_bytes": 60 * 1024 * 1024,
                "filtered_files": 0,
                "filtered_bytes": 0,
                "oversized_tg_files": 1,
                "oversized_tg_bytes": 55 * 1024 * 1024,
                "pruned_dirs": 0,
                "by_category": [{"category": "🎬 Videos", "files": 1, "bytes": 55 * 1024 * 1024, "share": 0.9}],
                "by_folder": [{"folder": folder_tmp, "files": 2, "bytes": 60 * 1024 * 1024, "eligible_files": 2, "eligible_bytes": 60 * 1024 * 1024, "oversized_tg_files": 1}],
                "largest_files": [
                    {"path": str(Path(folder_tmp) / "big_video.mp4"), "name": "big_video.mp4", "folder": folder_tmp, "size": 55 * 1024 * 1024, "category": "🎬 Videos", "oversized_tg": True},
                    {"path": str(sample_pending), "name": "pending_doc.txt", "folder": folder_tmp, "size": 5, "category": "📄 Documents", "oversized_tg": False},
                ],
                "cancelled": False,
            })
            app.update_idletasks()
            assert len(stdlg._storage_tree.get_children()) == 2
            stdlg._storage_oversized_var.set(True)
            stdlg._storage_search_var.set("big_video")
            app.update_idletasks()
            assert len(stdlg._storage_tree.get_children()) == 1
            stdlg.destroy()
            # Exercise Modified-Since-Backup Detector dialog & filtering
            app._open_modified_detector([folder_tmp])
            app.update_idletasks()
            mdlg = getattr(app, "_last_modified_dlg", None)
            assert mdlg is not None and mdlg.winfo_exists()
            mdlg._mod_render({
                "items": [{
                    "path": str(sample_pending),
                    "name": "pending_doc.txt",
                    "folder": folder_tmp,
                    "size": 512,
                    "mtime": 1700000000.0,
                    "modified_at": "2026-12-24 10:00",
                    "category": "📄 Documents",
                    "changed_tg": True,
                    "changed_gd": False,
                    "oversized_tg": False,
                    "dest_label": "Telegram",
                }],
                "total_modified": 1,
                "total_bytes": 512,
                "checked_tracked": 4,
                "truncated": False,
                "cancelled": False,
            })
            app.update_idletasks()
            assert len(mdlg._mod_tree.get_children()) == 1
            mdlg._mod_dest_var.set("Google Drive")
            app.update_idletasks()
            assert len(mdlg._mod_tree.get_children()) == 0
            mdlg._mod_dest_var.set("All")
            mdlg._mod_search_var.set("pending_doc")
            app.update_idletasks()
            assert len(mdlg._mod_tree.get_children()) == 1
            mdlg.destroy()
            app.watch_folders = []
            app.folder_destinations.clear()
            app.folder_ignore_patterns.clear()
            app.folder_threads.clear()
            app.folder_counts.clear()
            app.folder_coverage.clear()
        # Exercise Queue status tagging, pill counts, destination filter, empty-state overlay & sorting
        app._switch_tab("activity")
        app._queue_item_ui("C:/tmp/sample.pdf", "Telegram", "Uploading", 0.5, 0, "Uploading (50%)")
        app._queue_item_ui("C:/tmp/fail.zip", "Google Drive", "Error", 0.0, 2, "Network timeout")
        app._queue_item_ui("C:/tmp/done.jpg", "Telegram", "Completed", 1.0, 0, "Uploaded to Telegram")
        app.update_idletasks()
        assert app.v_health.get() == "Attention"
        assert app.queue_tree.exists("Telegram::C:/tmp/sample.pdf")
        assert "st_Uploading" in app.queue_tree.item("Telegram::C:/tmp/sample.pdf", "tags")
        assert "50%" in str(app.queue_tree.item("Telegram::C:/tmp/sample.pdf", "values")[5])
        assert "st_Error" in app.queue_tree.item("Google Drive::C:/tmp/fail.zip", "tags")
        assert "Showing 3/3" in app._queue_summary_var.get()
        assert app._queue_filter_btns["All"].cget("text") == "All (3)"
        assert app._queue_filter_btns["Errors"].cget("text") == "Errors (1)"
        # Clearing Error items restores Healthy status
        app._clear_queue_by_status("Error")
        app.update_idletasks()
        assert app.v_health.get() == "Healthy"
        # Re-add failed item for remaining sorting & detail strip checks
        app._queue_item_ui("C:/tmp/fail.zip", "Google Drive", "Error", 0.0, 2, "Network timeout")
        app.update_idletasks()
        # Destination filter + empty-state overlay + reset filters
        app._queue_dest_filter.set("Google Drive")
        app._repopulate_queue()
        app.update_idletasks()
        assert app.queue_tree.get_children() == ("Google Drive::C:/tmp/fail.zip",)
        app._queue_search.set("nonexistent_xyz_file")
        app.update_idletasks()
        assert len(app.queue_tree.get_children()) == 0
        assert bool(app._queue_empty_overlay.place_info())
        app._reset_queue_filters()
        app.update_idletasks()
        assert len(app.queue_tree.get_children()) == 3
        assert not app._queue_empty_overlay.place_info()
        # Exercise Prioritize Next action on a Waiting queue item
        app._queue_item_ui("C:/tmp/wait.txt", "Telegram", "Waiting", 0.0, 0, "Queued for Telegram")
        app.update_idletasks()
        promoted_paths = []
        app.uploader = type("MockSink", (), {"promote": lambda _self, p: (promoted_paths.append(p) or True)})()
        app.queue_tree.selection_set("Telegram::C:/tmp/wait.txt")
        app._prioritize_selected()
        assert "C:/tmp/wait.txt" in promoted_paths
        app.uploader = None
        app.queue_items.pop("Telegram::C:/tmp/wait.txt", None)
        app._repopulate_queue()
        app.update_idletasks()
        # Config round-trip & backward compatibility check
        exported = app._collect_config_dict()
        assert "custom_extensions" in exported
        assert "caption_template" in exported
        assert "folder_destinations" in exported
        assert "scheduled_scan_enabled" in exported
        assert "scheduled_scan_time" in exported
        assert "scheduled_scan_weekdays_only" in exported
        assert "queue_priority" in exported
        assert "daily_quota_mb" in exported
        assert "split_large_files" in exported
        assert "split_chunk_mb" in exported
        assert "telegram_thread_id" in exported
        assert "folder_ignore_patterns" in exported
        assert "folder_threads" in exported
        assert "max_file_age_days" in exported
        assert "drive_mirror_folders" in exported
        assert "auto_retry_failed_minutes" in exported
        assert "upload_delay_seconds" in exported
        assert exported["upload_delay_seconds"] == 180
        assert "auto_check_updates" in exported
        assert "skipped_update_version" in exported
        assert exported["eco_mode_enabled"] is True
        assert exported["eco_wake_interval_minutes"] == 30
        assert exported["eco_active_limit_minutes"] == 2
        assert exported["eco_power_throttle"] is True
        assert exported["power_guard_mode"] == "off"
        assert exported["daily_digest_enabled"] is False
        assert exported["daily_digest_time"] == "21:30"
        assert exported["daily_digest_weekdays_only"] is False
        assert exported["min_free_disk_mb"] == 500
        app._apply_config_dict({"theme": "dark"})  # legacy payload without newer keys
        assert any(e["title"] == "Export Portable Vault Bundle (.zip)…" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Restore Rolling Config Snapshot…" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Send Daily Telegram Digest Now" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Cycle On-Battery Power Guard" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Flush Waiting Grace-Delayed Files Now" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Check for Updates (GitHub)" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Cycle New-File Upload Grace Delay" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Eco Sync Now (Wake & Upload)" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Trim Process Memory (Free Unused RAM)" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Detect Modified Since Backup" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Backup Audit Report & Recent Transfers" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Zip & Upload Folder…" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Keyboard Shortcuts & Quick Guide" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Snooze Backups for 15 Minutes" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Reassemble Split Telegram Parts…" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Configure Folder Rules & Telegram Topics" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Toggle Drive Folder Mirroring" for e in app._get_command_palette_entries())
        assert any(e["title"] == "Retry All Failed Uploads" for e in app._get_command_palette_entries())
        # Exercise Command Palette (Ctrl+K) live filter & execution
        app._open_command_palette()
        app.update_idletasks()
        pd = getattr(app, "_last_palette_dlg", None)
        assert pd is not None and pd.winfo_exists()
        pd._palette_query_var.set("Go to Statistics")
        app.update_idletasks()
        assert len(pd._palette_state["visible"]) >= 1
        pd._palette_run()
        app.update_idletasks()
        assert app._active_tab == "stats"
        # Exercise Ctrl+F search focus helper
        app._focus_queue_search()
        assert hasattr(app, "_queue_search_entry") and app._queue_search_entry.winfo_exists()
        # Exercise Queue sorting and row selection detail bar
        app._sort_queue_column("file")
        app.update_idletasks()
        children = app.queue_tree.get_children()
        assert children[0] == "Telegram::C:/tmp/done.jpg"
        app.queue_tree.selection_set("Google Drive::C:/tmp/fail.zip")
        app._on_queue_select()
        assert "Network timeout" in app._queue_detail_var.get()
        # Exercise Statistics 7-day / 14-day toggle, destination split & interactive hover
        app._switch_tab("stats")
        app.update_idletasks()
        assert hasattr(app, "daily_chart") and app.daily_chart.winfo_exists()
        assert len(app.daily_chart.series) == 7
        app._set_stats_trend_days(14)
        app.update_idletasks()
        assert len(app.daily_chart.series) == 14
        app._set_stats_trend_days(7)
        app.update_idletasks()
        app.daily_chart._handle_leave()
        # Exercise Destinations tab per-destination stats & Drive Folder Mirroring toggle
        app._switch_tab("destinations")
        app.update_idletasks()
        app._toggle_drive_mirror_folders()
        assert app.v_drive_mirror_folders.get() is True
        app._toggle_drive_mirror_folders()
        assert app.v_drive_mirror_folders.get() is False
        # Exercise Dashboard interactive header pills, Quiet Hours override banner & Diagnostics dialog
        app._switch_tab("main")
        app.update_idletasks()
        assert hasattr(app, "_dash_health_pill") and app._dash_health_pill.winfo_exists()
        assert hasattr(app, "_dash_hero_accent") and app._dash_hero_accent.winfo_exists()
        assert hasattr(app, "_dash_quota_btn") and app._dash_quota_btn.winfo_exists()
        assert hasattr(app, "_dash_prio_btn") and app._dash_prio_btn.winfo_exists()
        app._cycle_daily_quota()
        assert app.v_daily_quota_label.get() == "250 MB"
        app._apply_quota_choice("Off")
        assert app.v_daily_quota_label.get() == "Off"
        app._cycle_queue_priority()
        assert app.v_queue_priority_label.get() == "Smallest Files First"
        app._cycle_queue_priority()
        assert app.v_queue_priority_label.get() == "Largest Files First"
        app._cycle_queue_priority()
        assert app.v_queue_priority_label.get() == "FIFO (Detection Order)"
        app.graph.push(2048.0)
        app.graph._on_motion(type("E", (), {"x": 20})())
        app.graph._on_leave()
        # Exercise Persistent Recent Transfers & Backup Audit Report dialog (Ctrl+R)
        app.stats.record_upload(1024, filename="report_sample.pdf", destination="Telegram", file_path="C:/tmp/report_sample.pdf")
        app._switch_tab("stats")
        app.update_idletasks()
        app._open_backup_report()
        app.update_idletasks()
        rdlg = getattr(app, "_last_report_dlg", None)
        assert rdlg is not None and rdlg.winfo_exists()
        assert len(rdlg._report_tree.get_children()) >= 1
        rdlg._report_search_var.set("report_sample")
        app.update_idletasks()
        assert len(rdlg._report_tree.get_children()) >= 1
        rdlg._report_dest_var.set("Google Drive")
        app.update_idletasks()
        assert len(rdlg._report_tree.get_children()) == 0
        rdlg.destroy()
        app._switch_tab("main")
        app.update_idletasks()
        app.running = True
        app._quiet_paused = True
        app._refresh_status_colors()
        app.update_idletasks()
        assert bool(app._dash_context_bar.winfo_children())
        app._override_quiet_hours()
        app.update_idletasks()
        assert app._quiet_override is True and app._quiet_paused is False
        app._quota_paused = True
        app._refresh_status_colors()
        app.update_idletasks()
        assert bool(app._dash_context_bar.winfo_children())
        app._override_daily_quota()
        app.update_idletasks()
        assert app._quota_paused is False and app._quota_override_date is not None
        # Exercise Timed Backup Snooze & Cancel Snooze
        assert hasattr(app, "btn_snooze") and app.btn_snooze.winfo_exists()
        app._snooze_backup(15)
        app.update_idletasks()
        assert app._snooze_paused is True and app.limiter.paused is True
        assert bool(app._dash_context_bar.winfo_children())
        app._cancel_snooze()
        app.update_idletasks()
        assert app._snooze_paused is False and app.limiter.paused is False
        app.running = False
        # Exercise Auto-Split toggle, chunk size & Reassemble Split Parts modal
        app._toggle_split_large_files()
        assert app.v_split_large_files.get() is True
        app._apply_split_chunk_choice("35 MB")
        assert app.v_split_chunk_mb.get() == "35"
        app._toggle_split_large_files()
        assert app.v_split_large_files.get() is False
        with tempfile.TemporaryDirectory() as split_tmp:
            p1 = Path(split_tmp) / "clip.mp4.part001"
            p2 = Path(split_tmp) / "clip.mp4.part002"
            p1.write_bytes(b"abc")
            p2.write_bytes(b"defg")
            app._open_split_reassembler()
            app.update_idletasks()
            rasm = getattr(app, "_last_reassemble_dlg", None)
            assert rasm is not None and rasm.winfo_exists()
            rasm._reasm_first_var.set(str(p1))
            app.update_idletasks()
            assert len(rasm._reasm_state["parts"]) == 2
            assert "2 part(s)" in rasm._reasm_info_var.get()
            rasm.destroy()
        app._open_shortcuts_modal()
        app.update_idletasks()
        sdlg = getattr(app, "_last_shortcuts_dlg", None)
        assert sdlg is not None and sdlg.winfo_exists()
        sdlg.destroy()
        app._open_health_diagnostics(live_probe=False)
        app.update_idletasks()
        ddlg = getattr(app, "_last_diag_dlg", None)
        assert ddlg is not None and ddlg.winfo_exists()
        ddlg._diag_render({
            "overall": "Healthy",
            "score": 100,
            "passed": 1,
            "warnings": 0,
            "errors": 0,
            "checks": [{"id": "folders", "title": "Watched Folders", "status": "ok", "detail": "Ready", "action": ""}],
        })
        app.update_idletasks()
        assert ddlg._diag_report is not None and ddlg._diag_report["score"] == 100
        ddlg.destroy()
        # Exercise Toast notification lifecycle (including optional action button)
        app._show_toast("Verification toast", "done", duration_ms=100, action_label="View Queue →", action_cmd=lambda: None)
        app.update_idletasks()
        assert app._toast_frame is not None and app._toast_frame.winfo_exists()
        app._dismiss_toast()
        assert app._toast_frame is None
        # Exercise History Inspector dialog, Caption Templates & Missing on disk filter on settings tab
        app._switch_tab("settings")
        app.update_idletasks()
        app._apply_caption_preset("Compact")
        app.update_idletasks()
        assert "quarterly_report.pdf" in app._caption_preview_var.get()
        app._apply_caption_preset("Standard")
        app.update_idletasks()
        app._open_history_inspector()
        app.update_idletasks()
        dlg = getattr(app, "_last_history_dlg", None)
        assert dlg is not None and dlg.winfo_exists()
        dlg._history_dest_var.set("Missing on disk")
        app.update_idletasks()
        dlg.destroy()
        # Exercise Dashboard stat-card jump shortcut
        app._jump_to_queue_filter("Errors")
        app.update_idletasks()
        assert app._active_tab == "activity"
        assert app._queue_status_filter.get() == "Errors"
        # Exercise Light & Dark theme toggle & segmented setter (also refreshes stats & activity cleanly)
        app._switch_tab("main")
        app.update_idletasks()
        # Exercise In-App Update Notification Banner, Update Modal & Upload Delay Cycler
        app._update_info = {
            "ok": True,
            "latest_version": "v5.99",
            "current_version": "v5.16",
            "update_available": True,
            "release_notes": "Test release notes for v5.99",
            "release_url": "https://github.com/collodev21/TelegramBackup/releases",
            "source_zip_url": "https://github.com/collodev21/TelegramBackup/archive/refs/heads/main.zip",
            "exe_url": "",
            "checksum_url": "",
        }
        app._refresh_update_banner()
        app.update_idletasks()
        assert bool(app._dash_update_bar.winfo_children())
        app._open_update_modal()
        app.update_idletasks()
        udlg = getattr(app, "_last_update_dlg", None)
        assert udlg is not None and udlg.winfo_exists()
        assert "v5.99" in udlg._update_title_var.get()
        udlg.destroy()
        app._dismiss_update_banner(skip_version=True)
        assert app._skipped_update_version == "v5.99"
        app._skipped_update_version = ""
        app._update_info = None
        app._refresh_update_banner()
        app._cycle_upload_delay()
        assert app.v_upload_delay_label.get() == "5 min"
        # Exercise Eco Sleep-Cycle badge toggle & RAM trim in Dashboard / Settings
        assert hasattr(app, "_dash_eco_badge") and app._dash_eco_badge.winfo_exists()
        app._toggle_eco_mode()
        assert app.v_eco_mode.get() is False
        app._toggle_eco_mode()
        assert app.v_eco_mode.get() is True
        app._trim_ram_now()
        # Exercise post-update proof confirmation banner & dismiss
        app._update_receipt = {
            "from_version": "v5.16",
            "to_version": "v5.18",
            "current_version": "v5.18",
            "mode": "exe",
            "sha256": "deadbeef12345678",
            "verified": True,
        }
        app._refresh_update_banner()
        app.update_idletasks()
        assert bool(app._dash_update_bar.winfo_children())
        app._dismiss_update_receipt()
        assert app._update_receipt is None
        # Exercise Power Guard Hero pill, override banner & Settings Quick-Jump bar
        assert hasattr(app, "_dash_power_badge") and app._dash_power_badge.winfo_exists()
        app.running = True
        app._power_paused = True
        app._refresh_status_colors()
        app.update_idletasks()
        assert bool(app._dash_context_bar.winfo_children())
        app._override_power_guard()
        app.update_idletasks()
        assert app._power_paused is False and app._power_override_date is not None
        app.running = False
        app._cycle_power_guard()
        assert app.v_power_guard_label.get() == "Pause Anytime on Battery"
        app._apply_config_dict({"power_guard_mode": "off"})
        app._switch_tab("settings")
        app.update_idletasks()
        assert hasattr(app, "_settings_jump_bar") and app._settings_jump_bar.winfo_exists()
        assert "system" in app._settings_sections and "eco" in app._settings_sections
        app._scroll_settings_to("system")
        app.update_idletasks()
        # Exercise Backup Sources filter/search toolbar & Rolling Config Snapshot modal
        app._switch_tab("folders")
        app.update_idletasks()
        assert hasattr(app, "_folders_toolbar") and app._folders_toolbar.winfo_exists()
        app._set_folders_status_filter("Paused")
        assert app._folders_status_filter.get() == "Paused"
        app._reset_folders_filters()
        assert app._folders_status_filter.get() == "All"
        app._open_snapshot_restore_modal()
        app.update_idletasks()
        sn_dlg = getattr(app, "_last_snapshot_dlg", None)
        assert sn_dlg is not None and sn_dlg.winfo_exists()
        sn_dlg.destroy()
        app._set_theme("light")
        app.update_idletasks()
        assert app.theme_name.get() == "light"
        app._switch_tab("stats")
        app.update_idletasks()
        app._toggle_theme()
        app.update_idletasks()
        assert app.theme_name.get() == "dark"
    except Exception as exc:
        _test_error = exc
    finally:
        app.destroy()


app.after(80, _exercise_dashboard)
app.mainloop()
if _test_error is not None:
    raise _test_error
print("GUI construction test passed")
