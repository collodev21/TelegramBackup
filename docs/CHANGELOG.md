# 📋 Changelog — TelegramBackup

All notable changes to this project are documented here.

---

## [v5.20] — 2027-01-02

### Added
- **Automatic Rolling Config Snapshots & Portable Vault Recovery Bundle (`rotate_config_snapshot`, `list_config_snapshots`, `redact_config_secrets`, `create_recovery_bundle`, `inspect_recovery_bundle`, `_open_snapshot_restore_modal`, `_export_recovery_bundle_ui`)**: Automatically preserves up to 5 rolling timestamped config snapshots (`.bak1`–`.bak5`) prior to every settings save without touching history files, paired with an off-thread **Portable Vault Bundle (.zip)** exporter (`manifest.json`, `config.json` with secret redaction by default or explicit opt-in private mode, plus history & stats stores) and a 1-click **Restore Snapshot** dialog.
- **Staging & OS Drive Low-Disk-Space Guard (`DEFAULT_MIN_FREE_DISK_MB`, `MIN_FREE_DISK_CHOICES`, `parse_min_free_disk_mb`, `format_min_free_disk_mb`, `get_disk_free_mb`, `evaluate_disk_space_guard`)**: Monitors free disk space on the staging volume (`Off`, `250 MB`, **`500 MB` default**, `1 GB`, `2 GB`, `5 GB`), aborts temporary folder-zip archives and `>50 MB` split-chunk writes cleanly before filling the OS drive, displays live **FREE DISK** telemetry in Settings, and integrates into Dashboard Hero warnings and System Health Diagnostics (`evaluate_backup_readiness`).

### UI Polish
- **Searchable, Filterable & Sortable Backup Sources Toolbar (`filter_watch_folders`, `sort_watch_folders`, `_set_folders_status_filter`)**: Added a live framed search input, clickable status pills (`All`, `Active`, `Paused`, `Pending`, `Missing`), and sorting (`Added Order`, `Pending First`, `Most Files`, `A–Z`) inside **Backup Sources** across both Dark and Light themes without rescanning disk.
- **Settings 5×2 Backup & Vault Action Grid + Restore Snapshot Modal**: Expanded **Settings → Backup & Restore Configuration** with **🧳 Vault Bundle** and **⏪ Restore Snapshot**, plus new `Ctrl+K` Command Palette actions.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.19] — 2027-01-01

### Added
- **Laptop AC/Battery Power Guard (`POWER_GUARD_CHOICES`, `power_guard_mode`, `get_windows_power_status`, `evaluate_power_guard`, `_check_power_guard_now`, `_override_power_guard`, `_cycle_power_guard`)**: Zero-dependency Windows `GetSystemPowerStatus` monitor in **Settings → Power, Eco Sleep-Cycle & Battery Guard** that automatically pauses uploads on battery power, below `50%` / `30%` / `20%` battery charge, or when Windows Battery Saver is active, with automatic resume on AC power, a clickable Dashboard Hero AC/Battery pill, Dashboard Hero **Run on Battery Today** one-click override, and full integration with System Health Diagnostics (`evaluate_backup_readiness`).
- **Scheduled Daily Telegram Backup Digest (`daily_digest_enabled`, `daily_digest_time`, `daily_digest_weekdays_only`, `should_send_daily_digest`, `build_telegram_digest_message`, `_send_telegram_digest_async`)**: Opt-in daily summary report sent asynchronously to your Telegram chat (plus one-click **📨 Send Digest Now** in **Settings → Telegram Connection** and `Ctrl+K` Command Palette) reporting uploaded files/data today, session & all-time totals, active folder coverage %, errors, health state, and Eco/Battery mode.
- **Live Grace-Delay Countdown & Instant Flush (`FolderWatcher.pending_delay_snapshot`, `FolderWatcher.flush_pending_delays`, `_flush_grace_waits`)**: Surfaces files currently waiting out the new-file rename/edit grace delay in the Dashboard Hero context banner with a one-click **Upload Waiting Now** button (and `Ctrl+K` Command Palette action).

### UI Polish
- **Sticky Settings Quick-Jump Bar & 2-Column System & Startup Grid**: Added a compact horizontal section jump bar (`Updates`, `Telegram`, `Drive`, `Bandwidth`, `Quiet Hours`, `Reliability`, `Eco & Battery`, `System`, `Backup & Health`, `Shortcuts`) at the top of Settings for instant scrolling, plus a 2-column card tile layout for **System & Startup** options across both Dark and Light themes.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.18] — 2026-12-31

### Fixed
- **Bulletproof Windows EXE Auto-Updater (`updater.py`, `build_windows_exe_swap_ps1`, `build_windows_exe_swap_script`, `launch_windows_exe_swap`, `prepare_and_launch_update`, `_clean_relaunch_env`)**:
  - Replaced the broken `timeout /t 1` + conflicting `DETACHED_PROCESS | CREATE_NO_WINDOW` CMD launch (where `timeout` failed immediately without a console and caused the swapper to abort before the old app exited) with a native PowerShell swap engine (`apply_update.ps1`, plus console-safe `ping`-based `apply_update.cmd` fallback) spawned cleanly via `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` + `DEVNULL`.
  - Waits for **both** the Python child PID (`os.getpid()`) and the PyInstaller `--onefile` bootloader parent PID (`os.getppid()`) before swapping.
  - Retries locked file replacement up to 30 times with exact byte-length verification, automatic `.old` rollback, clean relaunch even on failure, and detailed `update.log` diagnostics.
  - Cleared inherited PyInstaller bootstrap env vars (`_MEIPASS2`, `_PYI_*`, `TCL_LIBRARY`, `TK_LIBRARY`) before relaunching so the new EXE unpacks cleanly.

### Added
- **Post-Update Proof & Visible Relaunch (`write_update_receipt`, `consume_update_receipt`, `cleanup_old_exe_backup`, `--post-update`)**: Writes a verified update receipt (previous version, target version, SHA-256) before swapping, relaunches visibly (overriding `--minimized` for the post-update launch), and displays an unmistakable Dashboard confirmation banner (`✓ Successfully updated to TelegramBackup vX.Y`) proving the new binary is installed and active — or a warning with direct **Open Update Log** / **GitHub Releases** buttons if a swap failed.

### UI Polish
- **Compact High-DPI Sidebar Fit**: Tightened sidebar navigation row padding so both `Quick Jump` and the `Dark / Light` theme switcher remain 100% visible on compact `1366×768` / `125%` DPI laptop screens.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.17] — 2026-12-31

### Added
- **PC-Friendly Eco Sleep-Cycle Mode & 2-Minute Active Duty-Cycle Guard (`eco_mode_enabled`, `eco_wake_interval_minutes`, `eco_active_limit_minutes`, `ECO_WAKE_INTERVAL_CHOICES`, `ECO_ACTIVE_LIMIT_CHOICES`, `evaluate_eco_cycle_state`, `_enter_eco_sleep`, `_wake_eco_cycle`, `_trigger_eco_sync_now`)**: Stops continuous full-drive CPU and disk churn for all-day background use. In Eco Mode (default ON), TelegramBackup wakes on a schedule (`15 min`, **`30 min` default**, `1 hour`, or `2 hours`), runs a lightweight `os.scandir()` pass that respects `upload_delay_seconds` without opening file handles, uploads for at most **`2 minutes`** (`1m` / `2m` / `5m` / `10m` / `Unlimited`), flushes history once, tears down worker threads, trims RAM, and enters Deep Sleep (~0% CPU) until the next cycle or one-click **⚡ Sync Now** (in Dashboard Hero, Watching card, System Tray, and `Ctrl+K` Command Palette). You can still switch to **Real-Time Watching** anytime in 1 click.
- **Windows Efficiency Mode (EcoQoS) & Idle RAM Trimmer (`apply_windows_eco_mode`, `trim_process_memory`, `get_process_memory_mb`, `cleanup_stale_history_tmps`)**: Automatically lowers background priority / Windows 10–11 EcoQoS throttling when idle or minimized (`eco_power_throttle`), releases unused Python/Tk working-set memory back to Windows upon sleeping or hiding to tray, and cleans orphaned `.tgbackup_v3_*.tmp.*` history temp files older than 24 hours.

### Performance & UI Polish
- **Eliminated 35 MB History JSON Rewrite Storm & Unnecessary Disk Walks**: Increased `HistoryStore` & `DriveUploader` flush debounce from `3s` to **`45s`** (still flushing cleanly on stop/quit/removal), removed `sorted()` over 130k+ Drive history keys on periodic saves, switched `.tgbackup_v3_drive_history.json` writes to compact JSON (`separators=(",", ":")`), raised idle worker queue timeouts to `1.5s`, throttled background folder-count scans to every 10 minutes (only when the window is visible on Dashboard/Sources) + 5-minute tray-restore throttling, and slowed hidden/sleeping UI event polling from `80 ms` to **`650 ms`**.
- **Power & Eco Dashboard Badges + Settings Power Card**: Added live clickable `Eco 30m • 2m` Hero badge, `RAM XX MB` telemetry pill, Hero Eco Sleep/Syncing banner with one-click **⚡ Sync Now** / **Real-Time** controls, System Tray **⚡ Sync Now** & mode switcher, `evaluate_backup_readiness` Eco diagnostics check, and a new **POWER & ECO SLEEP-CYCLE** card in **Settings** across both Dark and Light themes.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.16] — 2026-12-30

### Added
- **In-App GitHub Auto-Update Notifications & Safe One-Click Updater (`updater.py`, `check_for_updates`, `prepare_and_launch_update`, `backup_user_settings`, `apply_source_zip_update`, `build_windows_exe_swap_script`, `_open_update_modal`)**: Automatically checks `collodev21/TelegramBackup` releases off the Tk main thread (configurable via `auto_check_updates` and `skipped_update_version`), displays a non-intrusive Dashboard update banner and Sidebar pill when a newer release ships, snapshots `.tgbackup_v3_config.json` before applying, verifies SHA-256 checksums + PE `MZ` signatures on Windows EXE updates with post-exit `.cmd` swap/rollback and automatic relaunch (and safe whitelist extraction for Python source installs), and publishes tagged GitHub Releases (`TelegramBackup.exe` + `SHA256SUMS.txt`) from CI without ever touching or losing user settings or backup history.
- **New-File Upload Grace Delay (`upload_delay_seconds`, `DEFAULT_UPLOAD_DELAY_SECONDS=180`, `UPLOAD_DELAY_CHOICES`, `parse_upload_delay_seconds`, `format_upload_delay`, `FolderWatcher(..., upload_delay=...)`)**: Waits a configurable grace period (default `3 min`; choices `Off (Instant)`, `30 sec`, `1 min`, `3 min`, `5 min`, `10 min`, `15 min`) before opening or uploading newly created files in watched folders without holding any file handle open. Automatically resets the countdown if you edit the file and cancels quietly if you rename or delete it — eliminating Windows `"file is open in another process"` lock errors while keeping manual Quick Upload and Scan Now instant.

### UI Redesign
- **Complete Modern GUI Overhaul (Dark & Light Themes)**:
  - **Windows 11 Native Dark/Light Titlebar Sync (`apply_windows_titlebar_theme`)** + refined **Obsidian / Emerald Dark** (`#0b0f17` / `#141c2b` / `#10b981`) and **Fluent Light** (`#f4f6fa` / `#ffffff` / `#059669`) palettes.
  - **Zero-Clipping Sidebar**: Redesigned compact brand header with fixed-width geometric navigation icons (`▦`, `◫`, `⇄`, `⛨`, `≡`, `◔`, `⚙`) and balanced footer spacing so Quick Jump and the Dark/Light theme switcher are 100% visible at default window size (`1180×760`).
  - **Dashboard Proportions & Telemetry**: Balanced vertical layout so **LIVE ACTIVITY** is always prominently visible above the fold with flat themed scrollbars (`_make_themed_log_box`), removed overlapping `SpeedGraph` footer text, and added clickable `⏳ Xm delay` Hero badge + Dashboard Update Banner.
  - **Readable Backup Sources, Destinations, File Filters, Activity, Statistics & Settings**: Upgraded Backup Sources header with a compact `Tools ▾` menu and 3-row folder cards so full folder paths are never squashed; wrapped Destinations in a smooth `ScrollableFrame` with proper text wrapping; fixed dark-mode disabled `Entry` backgrounds (`disabledbackground`/`disabledforeground`) in File Filters; fixed Activity & Queue column widths, filter bar, and action bar (`Export CSV` + `Retries` never clip); arranged Statistics `Today` / `Current Session` / `All Time` side-by-side in a 3-column KPI deck so trend charts render above the fold; and added a Software Updates card plus a balanced 4×2 Backup & Restore button grid in Settings.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.15] — 2026-12-29

### Added
- **Google Drive Folder Hierarchy Mirroring (`drive_mirror_folders`, `compute_drive_relative_dirs`, `GoogleDriveClient.ensure_folder_path`, `_toggle_drive_mirror_folders`)**: Opt-in setting (default `OFF` for 100% backward compatibility) in **Destinations** and **Settings → Google Drive Connection** that preserves watched folder names and nested subdirectories inside Google Drive using thread-safe Drive folder ID caching.
- **Automatic Failed-Upload Recovery Sweep (`auto_retry_failed_minutes`, `AUTO_RETRY_FAILED_CHOICES`, `parse_auto_retry_minutes`, `format_auto_retry_interval`, `collect_retryable_failed_items`, `should_auto_retry_failed`)**: Configure periodic automatic re-queueing of failed uploads (`Off`, `5 min`, `15 min`, `30 min`, `1 hour`) in **Settings → Reliability**; triggers cleanly only when running, online, and unpaused (respecting Quiet Hours, Daily Quota, and Snooze), with System Health Diagnostics and Command Palette integration.

### UI Polish
- **Visual Queue Progress Gauges & Unified 3 px Card Accent Bars**: Added crisp block progress bars (`format_queue_progress_cell`) in the **Activity & Queue** table, a 3 px accent bar on the Current Upload card, consistent 3 px color-coded top accent stripes across every **Statistics** card, and a dedicated **Google Drive Folder Mirroring** toggle card in **Destinations**.
- **Dashboard Live Activity Quick Filter & Hero Mode Chips**: Added an inline `⚠ Errors Only` / `All Events` filter toggle and `📋 Copy` button to the Dashboard **LIVE ACTIVITY** header, plus live Hero header badges for `🗂️ Drive Tree` and `🩹 Retry Xm` across Dark and Light themes.

### Fixed
- **Zero-Flicker Window Geometry During Uploads (`truncate_middle`, layout propagation lock)**: Prevented the application window from resizing or flickering as active upload filenames and status strings change length by locking `sidebar` (`pack_propagate(False)`) and `content` (`grid_propagate(False)`), stabilizing dynamic Hero/Activity/Sidebar label widths, and middle-truncating long active filenames while keeping file extensions visible.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.14] — 2026-12-28

### Added
- **Per-Folder Ignore Rules & Telegram Forum Topic Routing (`folder_ignore_patterns`, `telegram_thread_id`, `folder_threads`, `parse_telegram_thread_id`, `resolve_folder_thread`, `resolve_folder_filter`, `_open_folder_rules`)**: Configure per-folder custom ignore patterns (with quick presets including `+ Installers`), destination routing, and Telegram Supergroup Forum Topic / thread IDs (supporting numeric IDs or `https://t.me/c/.../42` links) globally in **Settings → Telegram Connection** or per folder via **Backup Sources → ⚙️ Rules**. Respected automatically by `Uploader`, `FolderWatcher`, `preview_backup_scan`, `collect_pending_files`, `compute_folder_coverage`, `detect_modified_files`, `scan_duplicate_files`, `analyze_storage_footprint`, and `create_folder_archive`.
- **File Age Cutoff Filter (`max_age_days`, `parse_max_age_days`, `format_max_age_days`, `_set_max_age_preset`)**: Skip legacy files older than N days (`Off`, `1d`, `7d`, `30d`, `90d`, `1y`, or custom day counts) in **File Filters → File Size, Age & Change Detection**, enforced across `FileFilter.should_include_file`, `FileFilter.explain`, `FolderWatcher`, Dry-Run Preview (`filtered_reasons["max_age"]`), Pending Explorer, Coverage Telemetry, and Filtered Folder Zip.

### UI Polish
- **Dashboard Coverage Capsule Meter & Live Speed-Limit Sync**: Added an interactive rounded overall backup coverage capsule meter (`draw_capsule_bar`) inside the Dashboard **WATCHING** card, live Hero mode chips (`📅 ≤Nd` and `💬 Topic #N`), and reactive `v_limit_badge` binding so cycling speed limits updates the Upload Speed telemetry footer immediately.
- **Unified 3 px Accent Bars & Backup Sources Rule Badges**: Added consistent 3 px color-coded top accent bars across all **File Filters** and **Settings** cards, quick age-cutoff preset buttons, and inline `💬 Topic #N` / `🛡️ N rules` badges with a dedicated **Folder Rules & Routing** modal in **Backup Sources** across both Dark and Light themes.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.13] — 2026-12-27

### Added
- **Smart Large-File Auto-Split & Reassembler (`split_large_files`, `split_chunk_mb`, `split_file_into_chunks`, `discover_split_parts`, `reassemble_split_parts`, `cleanup_split_parts`, `_open_split_reassembler`)**: Opt-in setting (default `OFF` for 100% backward compatibility) in **Settings → Telegram Connection** and **Destinations** that splits files larger than Telegram's 50 MB Bot API ceiling into numbered `.part001`, `.part002`, … chunks (`20 MB`, `35 MB`, `45 MB`, or `49 MB`), uploads them sequentially through the shared `BandwidthLimiter` with flood-wait retries, cleans temporary staging parts automatically, deduplicates on the original file's MD5, updates `preview_backup_scan`, `collect_pending_files`, `compute_folder_coverage`, and `detect_modified_files` accurately, and provides an off-thread **Reassemble Split Telegram Parts** modal with MD5 verification.
- **Timed Backup Snooze (`SNOOZE_PRESETS`, `parse_snooze_minutes`, `format_snooze_remaining`, `evaluate_snooze_state`, `_snooze_backup`, `_cancel_snooze`)**: Temporarily snooze uploads for `15 min`, `30 min`, `1 hour`, or `2 hours` from the Dashboard `⏱️ Snooze ▾` menu, the System Tray menu, or the `Ctrl+K` Command Palette with a live Hero countdown banner (`Resume Now`), System Health Diagnostics integration, and automatic resume when the timer expires.

### UI Polish
- **Hero Mode Badges, Destinations Reliability & Auto-Split Card**: Added live mode badges (e.g. `🧩 Split ≤45 MB`) in the Dashboard Hero header, 3 px color-coded top accent stripes and a 4-metric reliability grid (`UPLOADED`, `DATA SENT`, `PENDING`, `RELIABILITY %`) on **Destinations** cards alongside an interactive Large-File Auto-Split & Recovery card.
- **`SpeedGraph` Average-Speed Reference Line & Settings Card Accent Bars**: Added a dashed purple average-speed reference line to `SpeedGraph` matching `DailyTrendChart`, plus consistent 3 px color-coded top accent bars across major **Settings** cards in both Dark and Light themes.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.12] — 2026-12-26

### Added
- **Daily Upload Data Quota Guard (`daily_quota_mb`, `parse_data_quota`, `format_data_quota`, `evaluate_daily_quota`, `_override_daily_quota`)**: Set a daily upload budget (`250 MB`, `500 MB`, `1 GB`, `2 GB`, `5 GB`, `10 GB`, or custom `MB`/`GB`) in **Settings → Network & Bandwidth** or cycle presets directly from the **Dashboard Policy Grid**. When reached, transfers automatically pause via the shared `BandwidthLimiter` until midnight with a live Hero context banner (`Override Today`), System Health Diagnostics check, and Audit Report summary.
- **Filtered Folder Archive & Upload (`create_folder_archive`, `cleanup_stale_archives`, `_zip_and_upload_folder`)**: Pack any local folder off the Tk main thread into a compressed `.zip` archive (`Ctrl+Shift+Z`, Dashboard Quick Tools `📦 Zip`, or Command Palette) respecting active `FileFilter` directory pruning (`node_modules`, `.git`, `__pycache__`) and Smart Ignore, enqueue at urgent priority, warn on `>50 MB` Telegram caps, and auto-clean temporary staged archives after uploads finish.

### UI Polish
- **Dynamic Hero Accent Stripe, 3×2 Policy Grid & Live Quota Capsule Meters**: Added a 3 px state-reactive top accent bar to the Dashboard Hero Status Card, refactored the Dashboard policy strip into a balanced 3×2 grid, and added capsule quota progress meters (`draw_capsule_bar`) in Dashboard & Statistics across Dark and Light themes.
- **`SpeedGraph` Live Terminal Indicator & `F1` Keyboard Shortcuts Modal (`_open_shortcuts_modal`)**: Added a live pulsing/highlighted terminal dot on `SpeedGraph` plus a themed, categorized `F1` Keyboard Shortcuts & Quick Guide modal accessible from Settings, the Command Palette, or `F1`.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.11] — 2026-12-25

### Added
- **Smart Upload Queue Priority (`PriorityPathQueue`, `queue_priority`, `format_queue_priority`, `parse_queue_priority`)**: Choose **FIFO (Detection Order)**, **Smallest Files First**, or **Largest Files First** across both Telegram (`Uploader`) and Google Drive (`DriveUploader`) in **Settings → Reliability** or the Dashboard Policy Strip, with automatic priority boost for **Quick Upload** and a right-click **⚡ Prioritize Next** action in **Activity & Queue**.
- **Persistent Recent Transfers & Backup Audit Report (`StatsManager.recent_transfers_list`, `filter_recent_transfers`, `generate_backup_audit_report`, `export_backup_report_html`, `export_backup_report_md`, `_open_backup_report`)**: Persist the latest 200 completed transfers in `.tgbackup_v4_stats.json` (100% backward compatible with legacy stats files), inspect them across restarts in **Statistics** or via `Ctrl+R`, and export secret-free HTML or Markdown audit reports off the Tk main thread.

### UI Polish
- **Interactive `SpeedGraph` Hover Crosshair & Y-Axis Scale**: Hovering over the Dashboard Upload Speed chart displays a vertical hairline, sample highlight dot, and floating speed readout pill alongside subtle scale labels across both Dark and Light themes.
- **Sidebar Destination & Queue-Order Status Strip**: Added live clickable `📡 TG`, `☁️ Drive`, and `📶 Priority` status pills in the sidebar footer, plus **Statistics → Recent Backed-Up Files** card and `Ctrl+R` Command Palette integration.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.10] — 2026-12-24

### Added
- **Modified-Since-Backup Change Detector (`extract_latest_history_index`, `detect_modified_files`, `filter_modified_files`, `export_modified_csv`, `_open_modified_detector`)**: Off-thread scanner (`Ctrl+M`) that compares tracked eligible files on disk against recorded Telegram MD5 and Google Drive `mtime`/`size` history (respecting `FileFilter` directory pruning and per-folder routing) to catch edited files even when `watch_modified` is disabled, with search/destination filtering, selective re-backup queueing, pattern ignore, and CSV export.
- **Daily Scheduled Auto-Scan (`scheduled_scan_enabled`, `scheduled_scan_time`, `scheduled_scan_weekdays_only`, `should_run_scheduled_scan`)**: Configure a daily 24-hour `HH:MM` automatic backup scan (with optional Mon–Fri weekdays-only mode) in **Settings → Reliability** alongside Quiet Hours and periodic auto-rescan.

### UI Polish
- **Dashboard Quick Tools Strip, Daily Schedule Pill & Live Speed Telemetry Footer**: Added one-click Dashboard tool buttons (`Pending`, `Modified`, `Dupes`, `Storage`), a live `Daily` schedule pill in the Policy Strip, and an inline `AVG / PEAK / TODAY / Limit` telemetry footer on the Upload Speed card across Dark and Light themes.
- **Actionable Toast Notifications & Shortcut Integration**: Extended `_show_toast` with optional inline action buttons (e.g., `View Queue →`), added `Ctrl+M` shortcut + Command Palette integration, and refined Backup Sources header spacing.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.9] — 2026-12-23

### Added
- **Per-Folder Destination Routing (`folder_destinations`, `resolve_folder_route`, `_cycle_folder_dest`)**: Route individual watched folders to **TG + Drive**, **Telegram Only**, or **Drive Only** directly from **Backup Sources** cards, respected across live `FolderWatcher` events, background scans, `compute_folder_coverage`, `collect_pending_files`, and `preview_backup_scan` with 100% backward-compatible config persistence.
- **Local Storage & Large-File Footprint Analyzer (`analyze_storage_footprint`, `export_footprint_csv`, `_open_storage_analyzer`)**: Off-thread `os.scandir()` storage analyzer with `FileFilter` directory pruning that breaks down disk usage by file category and watched folder, flags `>50 MB` Drive-only files, lists the top largest eligible files with instant search/filter, one-click queueing/ignoring, and CSV export.

### UI Polish
- **Quick Command Palette (`Ctrl+K`, `filter_command_palette_entries`, `_open_command_palette`)**: Sleek keyboard-driven command palette accessible via `Ctrl+K` or the sidebar **Quick Jump** button to switch pages, launch tools, or trigger engine & theme actions in milliseconds.
- **Dark/Light Theme & Dashboard Navigation Polish**: Added hover-responsive `Vertical`/`Horizontal.TScrollbar` and `Treeview.Heading` styling across both Dark and Light themes, plus a **Full Queue →** quick-jump link on the Dashboard Live Activity header.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.8] — 2026-12-22

### Added
- **Local Duplicate Files & Wasted-Space Finder (`scan_duplicate_files`, `export_duplicates_csv`, `_open_duplicate_finder`)**: Fast off-thread two-phase duplicate scanner (file-size grouping → partial head/tail MD5 → full MD5) across watched folders respecting `FileFilter` directory pruning, highlighting reclaimable disk space and Telegram/Drive backup status with one-click **Open Folder**, **Ignore Path Pattern**, and **Export CSV**.
- **Customizable Telegram Caption Templates (`CAPTION_PRESETS`, `build_telegram_caption(..., template=..., folder=...)`)**: Personalize uploaded file captions using `Standard`, `Compact`, `Detailed`, or `Minimal` presets or custom placeholders (`{filename}`, `{size}`, `{folder}`, `{category}`, `{date}`, `{time}`, `{machine_id}`, `{version}`) with full HTML escaping, live preview in Settings, and backward-compatible `caption_template` persistence.

### UI Polish
- **Segmented Sidebar Theme Switcher & Unified Capsule Meters (`draw_capsule_bar`)**: Replaced the single theme button with a sleek `🌙 Dark` / `☀️ Light` segmented pill switcher in the sidebar, dynamic system tray tooltip status sync, and unified rounded capsule progress/coverage bars across Dashboard, Backup Sources, and Statistics.
- **Elevated `DailyTrendChart` & Stacked Destination Share Bar**: Upgraded `DailyTrendChart` with top-rounded bars and an edge-clamped floating canvas hover callout pill, plus a proportional stacked Telegram vs Google Drive share bar in Statistics across Dark and Light themes.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.7] — 2026-12-20

### Added
- **Pending Files Explorer & Selective Queueing (`collect_pending_files`, `filter_pending_files`)**: Inspect exact unbacked eligible files per watched folder or across all Backup Sources off the Tk main thread, see destination gaps (`Telegram`, `Google Drive`, `TG + Drive`, `Drive (>50MB)`), filter by query/destination, selectively queue individual files or all filtered results, or add ignore patterns directly from the explorer.
- **Pre-Flight System Health & Readiness Diagnostics (`evaluate_backup_readiness`, `format_diagnostics_report`)**: Off-thread readiness audit verifying watched folders, active destination credentials & live APIs, network reachability, queue errors/backlog, Quiet Hours/pause state, and local store writability with one-click remediation actions, dynamic Dashboard health sync, and secret-free report copying.
- **Quiet Hours Live Override (`_override_quiet_hours`)**: Override an active Quiet Hours pause directly from the Dashboard Hero context banner for the remainder of the current window without altering saved schedule settings.

### UI Polish
- **Interactive Dashboard Header Pill Bar & Hero Context Strip**: Replaced the static summary label with clickable Queue, Speed, and Health pills, plus a dynamic context banner inside the Hero Status Card that surfaces Quiet Hours overrides, Offline retry checks, or failed-upload jump links only when active.
- **Accent-Topped Stat Cards, Backup Sources Summary & Chart Average Line**: Added 3 px color-coded top accent bars to Dashboard metric cards, a live total-coverage summary header in Backup Sources with per-folder `Pending (N)` buttons, and a dashed N-day average reference line on `DailyTrendChart` across Dark and Light themes.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.6] — 2026-12-17

### Added
- **Per-Destination Analytics & Transfer Reliability (`by_destination`)**: `StatsManager` now records per-destination uploaded counts, transferred bytes, and errors (`record_upload(..., destination=...)`, `record_destination_error`, `destination_breakdown`) in `.tgbackup_v4_stats.json` (100% backward compatible with legacy stats files), surfacing exact Telegram vs Google Drive metrics in **Destinations** cards and a new **Uploads by Destination & Transfer Reliability** panel in **Statistics**.
- **Stale History Audit & One-Click Missing-File Pruner**: Added off-thread local-file existence checks (`annotate_history_existence`, `filter_history_records`, `find_missing_history_keys`) in the **Backup History Inspector** with a `Missing on disk` filter, `Local File` status column, and one-click **Prune Missing** action to clean orphaned history records without touching disk files.

### UI Polish
- **Non-Intrusive In-App Toast Notifications (`_show_toast`)**: Sleek floating bottom-right status pill banner across Dark and Light themes confirming actions like saving Settings/Filters, copying paths/logs, adding ignore presets, exporting CSVs, and switching themes without stealing focus.
- **Interactive 7D / 14D Trend Toggle & Visual Card Upgrades**: Segmented `7D` / `14D` toggle in **Statistics** with collision-free `DailyTrendChart` axis labels, modern 3-metric Destination cards with status pills, and zebra-striped History Inspector rows highlighting missing-on-disk items.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.5] — 2026-12-16

### Added
- **Custom Included Extensions (`custom_extensions`)**: Add specific extra extensions (e.g. `.md`, `.psd`, `.yml`, `.epub`, `.heic`) in File Filters when "Back up ALL file types" is unchecked, parsed via `parse_extensions`, saved backward-compatibly in `.tgbackup_v3_config.json`, and validated live in the Filter Rule Tester.
- **Per-Folder Backup Coverage Telemetry**: Fast, non-blocking background coverage calculation (`extract_history_paths`, `compute_folder_coverage`) with directory pruning so **Backup Sources** shows per-folder backed-up counts, percentages, and visual coverage bars, and the **Dashboard** summarizes overall coverage.
- **Activity Destination Filter & Forget-and-Reupload**: Filter the Activity & Queue table by destination (`All Destinations`, `Telegram`, `Google Drive`) via `filter_queue_items(..., dest_filter=...)`, plus a right-click **Forget & Re-Upload** action that clears only the selected file's history key off-thread and re-enqueues it.

### UI Polish
- **Framed Search Inputs & Queue Empty-State Card**: Replaced standalone entry + clear buttons with unified focus-reactive framed search inputs (`_make_search_box`) across Activity & Queue, Backup History Inspector, and Live Filter Rule Tester, plus a themed empty-state overlay in Activity & Queue with a one-click **Reset Filters** action.
- **Seamless Sidebar Hover & Header Version Pill**: Sidebar navigation rows smoothly highlight the full row including indicator stripe on hover, paired with a crisp version badge pill in the brand header across Dark and Light themes.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.4] — 2026-12-15

### Added
- **Directory-Pruning Ignore Presets & Fast Traversal**: One-click ignore presets (`Dev Artifacts`, `Logs & Temp`, `System Cache`) in File Filters (`IGNORE_PRESETS`, `merge_ignore_patterns`), plus directory-level pruning (`FileFilter.should_descend`, `skip_dir_cb` in `iter_files_scandir` / `count_files`) so folders like `node_modules`, `.git`, `__pycache__`, and `.venv` are skipped immediately during background scans and dry-run previews.
- **Selective Backup History Inspector & Queue CSV Export**: Searchable **Inspect / Forget Files…** dialog in Settings (`load_history_records`, `parse_history_record`, `remove_history_keys`) to inspect Telegram and Google Drive backup records and selectively forget individual files without wiping all history, plus one-click **Export CSV** in Activity & Queue (`export_queue_csv`).

### UI Polish
- **Dynamic Hero Card, Quick Policy Strip & Live Queue Pill Counters**: Dashboard Hero card and header summary badge dynamically adapt border color to engine state (`Watching`, `Paused` / `Quiet Hours`, `Offline`, `Stopped`); new Dashboard policy strip lets users cycle speed limits in one click; Activity & Queue filter pills show live counts (`All (N)`, `Active (N)`, `Completed (N)`, `Errors (N)`, `Skipped (N)`) with `Ctrl+F` search focus.
- **Interactive 7-Day Chart Hover Inspection**: Hovering over any bar in Statistics → `DailyTrendChart` highlights the bar and displays the day's exact date, file count, transferred bytes, and errors across both Dark and Light themes.

### Fixed
- Stopping backup no longer triggers a redundant `scan_on_startup` background pass, and `ScrollableFrame` cleanly unbinds mousewheel hooks on destruction.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.3] — 2026-12-14

### Added
- **File-Type Category & 7-Day Daily Upload Analytics**: `StatsManager` now records rolling 30-day daily upload history and per-category (`Documents`, `Images`, `Videos`, `Audio`, `Archives`, `Code`, etc.) counts and byte totals in `.tgbackup_v4_stats.json` (100% backward compatible with existing stats files).
- **Auto-Scan on Backup Start**: Optional `Scan watched folders automatically when backup starts` setting (`scan_on_startup`) in Settings → Reliability to catch files added while the app was closed or offline.
- **Queue Transfer Diagnostics & One-Click Pattern Ignore**: Queue items track transfer timestamps and exact skip/error reasons from Telegram and Google Drive, displayed in a live selected-item detail strip, plus a right-click **Ignore File / Extension Pattern** action.

### UI Polish
- **Visual Statistics Dashboard**: Scrollable Statistics page featuring a custom Dark/Light-themed `DailyTrendChart` 7-day bar chart and proportional horizontal file-category breakdown meters.
- **Sortable Queue Columns & Interactive Dashboard Shortcuts**: Click any Activity & Queue column header (`File`, `Size`, `Source`, `Destination`, `Status`, `Progress`, `Retries`) to sort ascending/descending, inspect live queue totals (`Showing X/Y • pending (size) • failed`), clear search inputs with `✕`, and click Dashboard stat cards to jump directly to filtered Queue or Statistics views.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.2] — 2026-12-13

### Added
- **Non-Destructive Dry-Run Scan Preview**: Run a background `os.scandir()` preview from the Dashboard, Backup Sources, or File Filters to see exact counts and total size of eligible uploads, duplicates, filtered files, and >50 MB Telegram-oversized files before queueing anything.
- **Live Filter Rule Tester**: Type any filename or relative path in File Filters to test active extensions, Smart Ignore, and custom glob patterns in real time (`FileFilter.explain`).
- **Configurable Periodic Auto-Rescan**: Optional background catch-up scan (`Off`, `15 min`, `30 min`, `1 hour`, `6 hours`) in Settings to pick up missed filesystem events from USB drives, network shares, or pre-start drops without duplicates.

### UI Polish
- **Status-Colored & Zebra-Striped Activity Queue**: Color-coded queue rows (`Uploading`, `Completed`, `Error`, `Retrying`, `Paused`, `Skipped`) with subtle zebra striping, double-click to open containing folder, and a themed right-click context menu.
- **Themed Dropdowns, Focus Rings, Status Indicator & Hover Tooltips**: Dark/Light-consistent `OptionMenu` popups, accent input focus borders, a live Hero status dot indicator, and hover tooltips on primary Dashboard controls.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.1] — 2026-12-10

### Added
- **Live Queue Search & Status Filter Pills**: Filter Activity & Queue entries in real time by filename/folder/destination and quick status pills (`All`, `Active`, `Completed`, `Errors`, `Skipped`).
- **Live Upload ETA**: Real-time remaining time estimate (`estimate_eta`) shown alongside upload progress on both Dashboard and Activity views.
- **App-wide Keyboard Shortcuts**: `Ctrl+U` (Quick Upload), `Ctrl+P` (Pause/Resume), `Ctrl+Shift+T` (Toggle Dark/Light Theme), and `Ctrl+1`–`Ctrl+7` (Switch sidebar pages), with an inline reference card in Settings.
- **Safe History Reset Utility**: Clear Telegram & Google Drive duplicate-tracking history from Settings (with confirmation; never modifies source files).

### UI Polish
- **Rounded Pill Progress Bar**: Upgraded `LiveProgressBar` to smooth pill-shaped end-caps matching Dark & Light themes.
- **Dynamic Live Status Colors & Sidebar Badges**: Status headers update color dynamically across Watching / Paused / Quiet Hours / Stopped / Offline states, with live folder & pending queue count badges in the sidebar.

### Compatibility
- 100% backward compatible with all `.tgbackup_v3_*` config/history/token files and `.tgbackup_v4_stats.json`.

---

## [v5.0] — 2026-12-09

### Added
- **Modern big-button UI**: Single-sidebar navigation (removed duplicate top tab bar), live upload progress bar on Dashboard & Activity views, Windows Per-Monitor High-DPI awareness, scrollable Settings / Backup Sources / File Filters pages, refined Dark & Light themes, and custom multi-resolution `assets/app_icon.ico` bundled in the Windows EXE and system tray.
- **Smart Ignore & advanced file filtering**: Auto-skips `~$*`, `*.tmp`, `*.part`, `*.crdownload`, `Thumbs.db`, `desktop.ini`, and `.DS_Store`, plus custom glob patterns, min/max file size bounds, atomic `on_moved` save detection, and optional `on_modified` watching.
- **Quick Upload File**: One-click button on the Dashboard to immediately upload any selected file(s) to all active destinations.
- **Per-folder controls**: Individual Pause/Resume, Open in Explorer, and async Scan buttons for every watched folder.
- **Quiet Hours schedule**: Automatically pauses and resumes uploads during configurable daytime or overnight schedules without overriding manual pause.
- **Inline Telegram credentials in Settings**: Edit Bot Token (with Show/Hide toggle) and Chat ID, test live connection, and reconnect directly from Settings.
- **Retry All Failed**, **CSV stats export**, **Export/Import JSON config**, and **working Start Minimized** (tray or taskbar + `--minimized` CLI flag).

### Performance
- Async iterative `os.scandir()` file counting and Upload Existing / folder scans (no UI freezes on 100k+ files).
- Persistent Telegram `HTTPXRequest` connection pooling (`async with Bot(...)`).
- Live streaming Telegram progress and speed telemetry via `ThrottledReader`.
- Adaptive Google Drive resumable chunk sizes: 4 MB when unlimited, scaling smoothly down to multiples of 256 KB under bandwidth limits.
- Atomic (`os.replace`) debounced history writes for both Telegram and Google Drive, plus atomic config & stats saves.
- HTML-escaped Telegram captions (`parse_mode="HTML"`) preventing formatting crashes on filenames with `_`, `*`, `<`, `>`, or `&`.

### Fixed
- Initialized missing `DriveUploader.on_speed` callback (preventing `AttributeError` during Google Drive uploads).

### Compatibility
- 100% backward compatible with existing `.tgbackup_v3_config.json`, `.tgbackup_v3_history.json`, `.tgbackup_v3_drive_token.json`, `.tgbackup_v3_drive_history.json`, and `.tgbackup_v4_stats.json`.

---

## [v4.0.1] — 2026-09-29

### Fixed
- Google Drive retry handling no longer shadows the module-level `time` import, preventing the worker from failing with `cannot access local variable 'time'`.

### Security
- No credentials, OAuth files, bot tokens, or local history files are included in the commit.

---

## [v4.0] — 2026-08-24

### Added
- Modern sidebar dashboard with destination cards, live health, current upload, queue, and speed summaries.
- Destination-aware Activity & Queue page with retry, queue-only removal, and clear actions.
- Shared token-bucket bandwidth limiter across Telegram and Google Drive, with unlimited, preset, and custom KB/s or MB/s values.
- Safe global pause/resume without destroying pending queues.
- Configurable file-stability checks and lightweight offline waiting with automatic resume.
- Daily, session, and all-time statistics with rate-limited persistence.
- General, reliability, and network settings with safe defaults and Windows notification preference.

### Compatibility
- Existing Telegram and Google Drive configuration, OAuth tokens, duplicate histories, watcher behavior, 50 MB Telegram limit, flood-wait handling, retry behavior, autostart, tray, and background mode remain in their original locations and formats.
- New settings are optional and loaded with defaults; source files are never deleted by queue actions.

---

## [v3.0] — 2026-03-14

### Added
- **Multi-folder watching** — add unlimited folders, each watched independently
- **Upload speed graph** — live animated canvas chart (KB/s / MB/s)
- **Day / Night theme** — one-click toggle, saved between sessions
- **5 skip stat counters** — Uploaded, Skipped, Oversized (>50MB), Errors, Duplicates
- **Flood control handling** — auto-waits exact Telegram retry time, counts down visibly
- **Exponential backoff** — automatic retry with increasing wait on network errors
- **Folder file counter** — shows how many folders and total files being watched
- **Polite rate limiting** — 1.5s delay between uploads to prevent flood errors
- **Folders tab** — add/remove folders from the dashboard without restarting
- **File Types tab** — change category filters from the dashboard
- **Log persistence** — log is kept in memory when switching tabs
- `Made by 3ala` credited in sidebar and every Telegram file caption

### Fixed
- Window flickering when filename changes in status bar (fixed-width labels)
- Minimize to tray now works even when backup is not running
- Background mode no longer requires pystray to hide the window
- Status text truncated to prevent sidebar layout shifts

### Changed
- Dashboard redesigned with tabbed navigation
- Stat cards enlarged with bigger numbers
- Sidebar accent stripe added

---

## [v2.0] — 2026-03-14

### Added
- **Machine ID** — unique hardware fingerprint per installation
- **Autostart with Windows** — registry-based startup
- **System tray** — minimize to clock area, right-click menu
- **Background mode** — keep backup alive after closing window
- **Multi-category file types** — 8 categories with individual toggles
- **Settings panel** — change options from dashboard without re-running wizard
- Duplicate prevention via MD5 hashing
- Config persisted between sessions

### Changed
- Wizard extended from 7 to 8 steps (added System Options step)
- File type selection redesigned with category grid

---

## [v1.0] — 2026-03-13

### Initial Release
- 7-step setup wizard
- Single folder watching via watchdog
- Auto-upload new files to Telegram
- Bot token + Chat ID configuration
- Upload existing files button
- Activity log
- Live connection test for bot token
- File type filter (extension list)
- Subfolder toggle
- Settings saved to JSON config
