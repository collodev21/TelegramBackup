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


def _exercise_dashboard():
    app.cur_step = 8
    for i in range(8):
        app.step_done[i] = True
    app._build_sidebar()
    for tab in ("main", "folders", "destinations", "filetypes", "activity", "stats", "settings"):
        app._switch_tab(tab)
        app.update_idletasks()
    # Exercise Live Filter Rule Tester on filetypes tab
    app._switch_tab("filetypes")
    app._filter_test_input.set("~$draft.docx")
    app.update_idletasks()
    assert "Excluded" in app._filter_test_result_lbl.cget("text")
    # Exercise Queue status tagging & filtering on activity tab
    app._switch_tab("activity")
    app._queue_item_ui("C:/tmp/sample.pdf", "Telegram", "Uploading", 0.5, 0)
    app._queue_item_ui("C:/tmp/fail.zip", "Google Drive", "Error", 0.0, 2)
    app.update_idletasks()
    assert app.queue_tree.exists("Telegram::C:/tmp/sample.pdf")
    assert "st_Uploading" in app.queue_tree.item("Telegram::C:/tmp/sample.pdf", "tags")
    assert "st_Error" in app.queue_tree.item("Google Drive::C:/tmp/fail.zip", "tags")
    # Exercise Light & Dark theme toggle
    app._toggle_theme()
    app.update_idletasks()
    assert app.theme_name.get() == "light"
    app._toggle_theme()
    app.update_idletasks()
    assert app.theme_name.get() == "dark"
    app.destroy()


app.after(80, _exercise_dashboard)
app.mainloop()
print("GUI construction test passed")
