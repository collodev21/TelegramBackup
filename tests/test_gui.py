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
        # Exercise File Filters Quick Ignore Presets + Live Filter Rule Tester
        app._switch_tab("filetypes")
        app._add_ignore_preset("Dev Artifacts")
        app._filter_test_input.set("node_modules/pkg/index.js")
        app.update_idletasks()
        assert "Excluded" in app._filter_test_result_lbl.cget("text")
        app._filter_test_input.set("~$draft.docx")
        app.update_idletasks()
        assert "Excluded" in app._filter_test_result_lbl.cget("text")
        # Exercise Queue status tagging, pill counts, sorting, diagnostics & filtering on activity tab
        app._switch_tab("activity")
        app._queue_item_ui("C:/tmp/sample.pdf", "Telegram", "Uploading", 0.5, 0, "Uploading (50%)")
        app._queue_item_ui("C:/tmp/fail.zip", "Google Drive", "Error", 0.0, 2, "Network timeout")
        app._queue_item_ui("C:/tmp/done.jpg", "Telegram", "Completed", 1.0, 0, "Uploaded to Telegram")
        app.update_idletasks()
        assert app.queue_tree.exists("Telegram::C:/tmp/sample.pdf")
        assert "st_Uploading" in app.queue_tree.item("Telegram::C:/tmp/sample.pdf", "tags")
        assert "st_Error" in app.queue_tree.item("Google Drive::C:/tmp/fail.zip", "tags")
        assert "Showing 3/3" in app._queue_summary_var.get()
        assert app._queue_filter_btns["All"].cget("text") == "All (3)"
        assert app._queue_filter_btns["Errors"].cget("text") == "Errors (1)"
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
        # Exercise Statistics 7-day chart & interactive hover
        app._switch_tab("stats")
        app.update_idletasks()
        assert hasattr(app, "daily_chart") and app.daily_chart.winfo_exists()
        app.daily_chart._handle_leave()
        # Exercise History Inspector dialog on settings tab
        app._switch_tab("settings")
        app.update_idletasks()
        app._open_history_inspector()
        app.update_idletasks()
        # Exercise Dashboard stat-card jump shortcut
        app._jump_to_queue_filter("Errors")
        app.update_idletasks()
        assert app._active_tab == "activity"
        assert app._queue_status_filter.get() == "Errors"
        # Exercise Light & Dark theme toggle (also refreshes stats & activity cleanly)
        app._toggle_theme()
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
