import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Keep the test isolated from any real user configuration on both Windows & Linux.
_tmp_home = tempfile.mkdtemp(prefix="telegrambackup-test-home-")
os.environ["HOME"] = _tmp_home
os.environ["USERPROFILE"] = _tmp_home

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
        app._cycle_quick_speed()
        assert app.v_limit_label.get() == "512 KB/s"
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
            app.watch_folders = []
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
        # Config round-trip & backward compatibility check
        exported = app._collect_config_dict()
        assert "custom_extensions" in exported
        assert "caption_template" in exported
        app._apply_config_dict({"theme": "dark"})  # legacy payload without custom_extensions/caption_template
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
        # Exercise Destinations tab per-destination stats
        app._switch_tab("destinations")
        app.update_idletasks()
        # Exercise Dashboard interactive header pills, Quiet Hours override banner & Diagnostics dialog
        app._switch_tab("main")
        app.update_idletasks()
        assert hasattr(app, "_dash_health_pill") and app._dash_health_pill.winfo_exists()
        app.running = True
        app._quiet_paused = True
        app._refresh_status_colors()
        app.update_idletasks()
        assert bool(app._dash_context_bar.winfo_children())
        app._override_quiet_hours()
        app.update_idletasks()
        assert app._quiet_override is True and app._quiet_paused is False
        app.running = False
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
        # Exercise Toast notification lifecycle
        app._show_toast("Verification toast", "done", duration_ms=100)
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
