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
app.after(150, app.destroy)
app.mainloop()
print("GUI construction test passed")
