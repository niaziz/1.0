"""Window for the recorder. In the repo folder, run: uv run python gui.py"""

import os
import subprocess
import sys
import time

try:
    import tkinter as tk
    from tkinter import filedialog, font, messagebox, ttk
except ModuleNotFoundError:
    sys.exit(
        "This Python has no tkinter, which the window needs. Install it with\n"
        "  Debian/Ubuntu: sudo apt install python3-tk\n"
        "  macOS (Homebrew Python): brew install python-tk\n"
        "or use uv's own Python: uv run --managed-python python gui.py"
    )

from pathlib import Path

import gui_backend as backend
from control import finished_videos

BG, PANEL, FIELD, LINE = "#16181d", "#1e2128", "#282c35", "#3a3f4b"
TEXT, MUTED, ACCENT, ACCENT_HOVER = "#eceef2", "#a0a6b3", "#e0294f", "#c41f42"
STATUS_COLORS = {
    "Recording": "#ff6b86",
    "Waiting for live": "#8ab4f8",
    "Watching follows": "#8ab4f8",
    "Finished": "#7fd1a0",
    "Saved": "#7fd1a0",
    "Failed": "#f5b35c",
    "Retrying": "#f5b35c",
    "Stopped": MUTED,
}
MODES = {
    "Wait until live, then record": "automatic",
    "Record now": "manual",
    "Record everyone I follow": "followers",
}
MAX_LOG_LINES = 2000


def open_path(path):
    if sys.platform == "win32":
        os.startfile(path)
    else:
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen(
            [opener, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )


def clock(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes // 60}:{minutes % 60:02}:{seconds:02}"


def file_size(size):
    megabytes = size / 1024**2
    return f"{megabytes / 1024:.2f} GB" if megabytes >= 1024 else f"{megabytes:.1f} MB"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("TikTok Live Recorder")
        self.jobs = {}  # table row -> job
        self.videos = {}  # table row -> path
        self.closing = False
        self.values = {
            key: (tk.BooleanVar if isinstance(value, bool) else tk.StringVar)(
                self, value
            )
            for key, value in backend.load_settings().items()
        }
        self.message = tk.StringVar(self)
        self._style()
        self._build()
        self.update_idletasks()
        # Measured, not fixed: high-DPI screens need more pixels.
        self.minsize(self.winfo_reqwidth(), self.winfo_reqheight())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._refresh()

    # Layout

    def _style(self):
        self.configure(bg=BG)
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            ".",
            background=BG,
            foreground=TEXT,
            fieldbackground=FIELD,
            bordercolor=LINE,
            lightcolor=LINE,
            darkcolor=LINE,
            troughcolor=BG,
            arrowcolor=TEXT,
            insertcolor=TEXT,
            selectbackground=ACCENT,
            selectforeground="#ffffff",
            focuscolor=MUTED,
        )
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Message.TLabel", foreground="#f5b35c")
        self.bold = font.nametofont("TkDefaultFont").copy()
        self.bold.configure(weight="bold")
        style.configure("Head.TLabel", font=self.bold)
        style.configure("TScrollbar", background=LINE)
        style.map(
            "TScrollbar",
            background=[("disabled", PANEL)],
            arrowcolor=[("disabled", PANEL)],
            bordercolor=[("disabled", PANEL)],
            lightcolor=[("disabled", PANEL)],
            darkcolor=[("disabled", PANEL)],
        )
        style.configure("TButton", background=FIELD, padding=(14, 7))
        style.map(
            "TButton",
            background=[("disabled", PANEL), ("active", LINE)],
            foreground=[("disabled", "#6b7180")],
        )
        style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff")
        style.map("Accent.TButton", background=[("active", ACCENT_HOVER)])
        style.configure("TEntry", padding=7)
        style.map(
            "TEntry",
            bordercolor=[("focus", ACCENT)],
            fieldbackground=[("disabled", PANEL)],
            foreground=[("disabled", "#6b7180")],
        )
        style.configure("TCombobox", padding=7, background=FIELD)
        style.map("TCombobox", fieldbackground=[("readonly", FIELD)])
        style.map("TCheckbutton", background=[("active", BG)])
        style.configure(
            "TCheckbutton", indicatorbackground=FIELD, indicatorforeground=TEXT
        )
        style.configure("TNotebook", borderwidth=0, tabmargins=(12, 8, 12, 0))
        style.configure("TNotebook.Tab", background=BG, padding=(18, 8))
        style.map(
            "TNotebook.Tab",
            background=[("selected", FIELD)],
            foreground=[("!selected", MUTED)],
            padding=[("selected", (18, 8))],
            expand=[("selected", (0, 0, 0, 0))],
            bordercolor=[("!selected", BG)],
            lightcolor=[("!selected", BG)],
        )
        # The row must grow with the font, or high-DPI screens cut the text.
        height = font.nametofont("TkDefaultFont").metrics("linespace") + 14
        style.configure(
            "Treeview", background=PANEL, fieldbackground=PANEL, rowheight=height
        )
        style.map("Treeview", background=[("selected", LINE)])
        style.configure(
            "Treeview.Heading", background=FIELD, foreground=MUTED, padding=6
        )
        style.map("Treeview.Heading", background=[("active", FIELD)])
        # The drop-down list is a classic Tk widget that styles don't reach.
        for option, color in {
            "background": FIELD,
            "foreground": TEXT,
            "selectBackground": ACCENT,
            "selectForeground": "#ffffff",
        }.items():
            self.option_add(f"*TCombobox*Listbox.{option}", color)

    def _build(self):
        ttk.Label(self, textvariable=self.message, style="Message.TLabel").pack(
            side="bottom", fill="x", padx=20, pady=(0, 10)
        )
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        pages = [ttk.Frame(self.tabs, padding=20) for _ in range(3)]
        for page, title in zip(pages, ("Record", "Recordings", "Settings")):
            self.tabs.add(page, text=title)
        self._build_record(pages[0])
        self._build_recordings(pages[1])
        self._build_settings(pages[2])
        self.tabs.bind("<<NotebookTabChanged>>", lambda _: self._tab_changed())

    def _tab_changed(self):
        if not self.closing:
            self.message.set("")
        self.list_videos()

    def _build_record(self, page):
        page.columnconfigure(0, weight=1)
        page.rowconfigure(3, weight=3)
        page.rowconfigure(6, weight=2)

        ttk.Label(page, text="TikTok username or link", style="Head.TLabel").grid(
            sticky="w"
        )
        form = ttk.Frame(page)
        form.grid(row=1, sticky="ew", pady=(6, 4))
        form.columnconfigure(0, weight=1)
        self.target = ttk.Entry(form, textvariable=self.values["targets"])
        self.target.grid(row=0, column=0, sticky="ew")
        self.target.bind("<Return>", lambda _: self.start())
        self.target.focus()
        self.mode = ttk.Combobox(form, values=list(MODES), state="readonly", width=27)
        saved = self.values["mode"].get()
        self.mode.set(next((k for k, v in MODES.items() if v == saved), [*MODES][0]))
        self.mode.bind("<<ComboboxSelected>>", lambda _: self._mode_changed())
        self.mode.grid(row=0, column=1, padx=8)
        ttk.Button(form, text="Start", style="Accent.TButton", command=self.start).grid(
            row=0, column=2
        )
        self.hint = ttk.Label(page, style="Muted.TLabel")
        self.hint.grid(row=2, sticky="w", pady=(0, 14))
        self._mode_changed()

        self.job_table = self._table(
            page, 3, {"Name": 190, "Status": 150, "Time": 80, "Details": 360}
        )
        self.job_table.bind("<<TreeviewSelect>>", lambda _: self._update_buttons())
        for status, color in STATUS_COLORS.items():
            self.job_table.tag_configure(status, foreground=color)
        buttons = ttk.Frame(page)
        buttons.grid(row=4, sticky="ew", pady=(10, 16))
        self.stop_button = ttk.Button(
            buttons, text="Stop selected", command=self.stop_selected
        )
        self.stop_all_button = ttk.Button(
            buttons, text="Stop all", command=self.stop_all
        )
        self.clear_button = ttk.Button(
            buttons, text="Clear finished", command=self.clear_finished
        )
        self.stop_button.pack(side="left")
        self.stop_all_button.pack(side="left", padx=8)
        self.clear_button.pack(side="right")

        ttk.Label(page, text="Log", style="Head.TLabel").grid(row=5, sticky="w")
        self.log = tk.Text(
            page,
            height=5,
            state="disabled",
            wrap="word",
            bg=PANEL,
            fg=MUTED,
            font="TkFixedFont",
            relief="flat",
            padx=10,
            pady=8,
            highlightthickness=0,
        )
        self.log.grid(row=6, sticky="nsew", pady=(6, 0))
        self._scrollbar(page, self.log, 6)

    def _build_recordings(self, page):
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        self.folder_label = ttk.Label(page, style="Muted.TLabel")
        self.folder_label.grid(row=0, sticky="w", pady=(0, 10))
        self.video_table = self._table(
            page, 1, {"File": 420, "Size": 100, "Finished": 160}
        )
        self.video_table.bind("<Double-1>", lambda _: self.play())
        self.video_table.bind("<Return>", lambda _: self.play())
        self.video_table.bind("<<TreeviewSelect>>", lambda _: self._update_buttons())
        buttons = ttk.Frame(page)
        buttons.grid(row=2, sticky="ew", pady=(10, 0))
        self.play_button = ttk.Button(buttons, text="Play", command=self.play)
        self.upload_button = ttk.Button(
            buttons, text="Upload to Telegram", command=self.upload
        )
        self.play_button.pack(side="left")
        self.upload_button.pack(side="left", padx=8)
        ttk.Button(buttons, text="Open folder", command=self.open_folder).pack(
            side="right"
        )

    def _build_settings(self, page):
        page.columnconfigure(1, weight=1)
        cookies = backend.read_json(backend.COOKIES)
        telegram = backend.read_json(backend.TELEGRAM)
        self.logins = {
            "sessionid_ss": tk.StringVar(self, cookies.get("sessionid_ss", "")),
            "api_id": tk.StringVar(self, telegram.get("api_id", "")),
            "api_hash": tk.StringVar(self, telegram.get("api_hash", "")),
            "chat_id": tk.StringVar(self, telegram.get("chat_id", "me")),
        }
        row = 0

        def field(label, variable, hint, secret=False):
            nonlocal row
            ttk.Label(page, text=label).grid(row=row, sticky="w", padx=(0, 16), pady=4)
            entry = ttk.Entry(page, textvariable=variable, show="•" if secret else "")
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            if hint:
                ttk.Label(page, text=hint, style="Muted.TLabel").grid(
                    row=row, column=2, sticky="w", padx=(12, 0)
                )
            row += 1

        def heading(text):
            nonlocal row
            ttk.Label(page, text=text, style="Head.TLabel").grid(
                row=row, columnspan=3, sticky="w", pady=(14 if row else 0, 4)
            )
            row += 1

        values = self.values
        heading("Recording")
        field("Save to", values["output"], "")
        ttk.Button(page, text="Browse…", command=self.browse).grid(
            row=row - 1, column=2, sticky="w", padx=(12, 0)
        )
        field("Check every (minutes)", values["interval"], "While waiting for a live")
        field("Maximum length (minutes)", values["max_minutes"], "Blank = whole live")
        field("Bitrate", values["bitrate"], "Blank = original, or e.g. 2M")
        field("Proxy", values["proxy"], "http://user:pass@host:port")
        heading("TikTok login (private lives and people you follow)")
        field("sessionid_ss cookie", self.logins["sessionid_ss"], "", secret=True)
        heading("Telegram")
        field("API ID", self.logins["api_id"], "From my.telegram.org")
        field("API hash", self.logins["api_hash"], "", secret=True)
        field("Send to", self.logins["chat_id"], "me = Saved Messages")
        ttk.Checkbutton(
            page, text="Upload each new recording", variable=values["telegram"]
        ).grid(row=row, column=1, sticky="w", pady=4)
        ttk.Button(
            page, text="Save settings", style="Accent.TButton", command=self.save
        ).grid(row=row + 1, column=1, sticky="w", pady=(12, 0))

    def _table(self, page, row, columns):
        table = ttk.Treeview(page, columns=list(columns), show="headings", height=4)
        for name, width in columns.items():
            table.heading(name, text=name, anchor="w")
            table.column(name, width=width, stretch=name in ("Details", "File"))
        table.grid(row=row, sticky="nsew")
        self._scrollbar(page, table, row)
        return table

    def _scrollbar(self, page, widget, row):
        bar = ttk.Scrollbar(page, command=widget.yview)
        bar.grid(row=row, column=1, sticky="ns")
        widget.configure(yscrollcommand=bar.set)

    # Recording

    def _mode_changed(self):
        mode = MODES[self.mode.get()]
        self.values["mode"].set(mode)
        self.target.configure(state="disabled" if mode == "followers" else "normal")
        self.hint.configure(
            text="Uses the TikTok login in Settings."
            if mode == "followers"
            else "Separate several with spaces. A room ID works too."
        )

    def start(self):
        settings = {key: value.get() for key, value in self.values.items()}
        try:
            self._save(settings)
            if settings["mode"] == "followers":
                if not self.logins["sessionid_ss"].get().strip():
                    raise ValueError("Add your TikTok login in Settings first.")
                targets = [("People I follow", [])]
            else:
                targets = backend.parse_targets(settings["targets"])
                if not targets:
                    raise ValueError("Enter a TikTok username or link.")
            args = backend.build_args(settings)
            busy = {job.label for job in self.jobs.values() if job.active}
            skipped = [label for label, _ in targets if label in busy]
            for label, target in targets:
                if label not in busy:
                    self._add_job(backend.Recorder(label, [*target, *args]))
        except (ValueError, OSError) as error:
            self.message.set(str(error))
            return
        self.message.set(f"Already running: {', '.join(skipped)}" if skipped else "")

    def _add_job(self, job):
        for row, old in list(self.jobs.items()):
            if old.label == job.label and not old.active:
                self._drain_log(old)
                self._remove_job(row)
        self.jobs[self.job_table.insert("", "end")] = job

    def _remove_job(self, row):
        del self.jobs[row]
        self.job_table.delete(row)

    def _recorders(self, rows=None):
        jobs = self.jobs.values() if rows is None else [self.jobs[r] for r in rows]
        return [
            job
            for job in jobs
            if isinstance(job, backend.Recorder) and job.active and not job.stopping
        ]

    def stop_selected(self):
        for job in self._recorders(self.job_table.selection()):
            job.stop()

    def stop_all(self):
        for job in self._recorders():
            job.stop()

    def clear_finished(self):
        for row, job in list(self.jobs.items()):
            if not job.active:
                self._drain_log(job)
                self._remove_job(row)

    def _refresh(self):
        finished = False
        for row, job in self.jobs.items():
            self._drain_log(job)
            status = job.status
            since = getattr(job, "recording_since", None)
            shown = (
                job.label,
                status,
                clock(time.time() - since) if since else "",
                job.detail,
            )
            if self.job_table.item(row, "values") != shown:
                finished |= status in ("Saved", "Finished", "Stopped")
                self.job_table.item(row, values=shown, tags=(status,))
        if finished:
            self.list_videos()
        self._update_buttons()
        if self.closing and not any(job.active for job in self.jobs.values()):
            self.destroy()
            return
        self.after(250, self._refresh)

    def _drain_log(self, job):
        if not job.lines:
            return
        at_end = self.log.yview()[1] >= 0.999
        self.log.configure(state="normal")
        while job.lines:
            line = job.lines.popleft()
            self.log.insert(
                "end", f"{time.strftime('%H:%M:%S')}  {job.label}  {line}\n"
            )
        extra = int(self.log.index("end-1c").split(".")[0]) - MAX_LOG_LINES
        if extra > 0:
            self.log.delete("1.0", f"{extra + 1}.0")
        self.log.configure(state="disabled")
        if at_end:
            self.log.see("end")

    def _update_buttons(self):
        def enable(button, on):
            button.state(["!disabled" if on else "disabled"])

        enable(self.stop_button, self._recorders(self.job_table.selection()))
        enable(self.stop_all_button, self._recorders())
        enable(self.clear_button, any(not job.active for job in self.jobs.values()))
        enable(self.play_button, self.video_table.selection())
        enable(self.upload_button, self.video_table.selection())

    # Recordings

    def _folder(self):
        return Path(self.values["output"].get().strip() or ".").expanduser()

    def list_videos(self):
        selected = {self.videos[row] for row in self.video_table.selection()}
        self.video_table.delete(*self.video_table.get_children())
        self.videos = {}
        folder = self._folder()
        for path in reversed(finished_videos(folder)):
            info = path.stat()
            row = self.video_table.insert(
                "",
                "end",
                values=(
                    path.name,
                    file_size(info.st_size),
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(info.st_mtime)),
                ),
            )
            self.videos[row] = path
            if path in selected:
                self.video_table.selection_add(row)
        self.folder_label.configure(
            text=str(folder) if self.videos else f"No finished recordings in {folder}"
        )

    def _selected_videos(self):
        return [self.videos[row] for row in self.video_table.selection()]

    def play(self):
        for path in self._selected_videos()[:1]:
            self._open(path)

    def open_folder(self):
        folder = self._folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.message.set(str(error))
            return
        self._open(folder)

    def _open(self, path):
        try:
            open_path(path)
        except OSError as error:
            self.message.set(f"Cannot open {path}: {error}")

    def upload(self):
        if not backend.telegram_ready():
            self.message.set("Fill in the Telegram API ID and hash in Settings first.")
            return
        busy = {job.label for job in self.jobs.values() if job.active}
        for path in self._selected_videos():
            if f"Upload {path.name}" not in busy:
                self._add_job(backend.Upload(path.resolve()))
        self.tabs.select(0)

    # Settings

    def browse(self):
        folder = filedialog.askdirectory(initialdir=self._folder(), parent=self)
        if folder:
            self.values["output"].set(folder)

    def _save(self, settings):
        backend.write_private_json(backend.SETTINGS, settings)
        logins = {key: value.get().strip() for key, value in self.logins.items()}
        cookies = {"sessionid_ss": logins.pop("sessionid_ss")}
        if logins["api_id"] and not logins["api_id"].isdecimal():
            raise ValueError("The Telegram API ID is a number.")
        for path, new in ((backend.COOKIES, cookies), (backend.TELEGRAM, logins)):
            old = backend.read_json(path)
            # Keep the files, and what else they hold, untouched when possible.
            if any(str(old.get(key, "")) != value for key, value in new.items()):
                backend.write_private_json(path, {**old, **new})

    def save(self):
        settings = {key: value.get() for key, value in self.values.items()}
        try:
            self._save(settings)
            backend.build_args(settings)
        except (ValueError, OSError) as error:
            self.message.set(str(error))
            return
        self.message.set("Settings saved. They apply to recordings you start now.")

    def close(self):
        active = [job for job in self.jobs.values() if job.active]
        if active and not self.closing:
            if not messagebox.askokcancel(
                "Stop and close?",
                "Recordings will be stopped and converted to MP4. "
                "The window closes when everything is done.",
                parent=self,
            ):
                return
            self.message.set("Finishing up. The window closes when it is done.")
            self.stop_all()
        self.closing = True


if __name__ == "__main__":
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text
    App().mainloop()
