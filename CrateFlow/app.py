from __future__ import annotations

import datetime
import threading
import tkinter as tk
from tkinter import messagebox, ttk

import controller


TITLE = "\u7f51\u6613\u4e91\u97f3\u4e50\u8f6c\u6362\u52a9\u624b"
STATUS_RUNNING = "\u5df2\u6253\u5f00\u76d1\u542c"
STATUS_STOPPED = "\u5df2\u505c\u6b62"
STATUS_WORKING = "\u6b63\u5728\u5904\u7406\uff0c\u8bf7\u7a0d\u5019..."

BTN_START = "\u5f00\u542f\u76d1\u542c"
BTN_STOP = "\u505c\u6b62\u76d1\u542c"
BTN_ONCE = "\u7acb\u5373\u5904\u7406\u4e00\u6b21"
BTN_OPEN = "\u6253\u5f00\u8f93\u51fa\u76ee\u5f55"
BTN_REFRESH = "\u5237\u65b0\u6b4c\u66f2\u5217\u8868"

TAB_SONGS = "\u5df2\u8f6c\u6362\u6b4c\u66f2"
TAB_LOG = "\u8fd0\u884c\u65e5\u5fd7"

COL_FILE = "\u6587\u4ef6\u540d"
COL_SOURCE = "\u539f\u59cb\u6587\u4ef6"
COL_OUTPUT = "\u8f93\u51fa\u8def\u5f84"
COL_CREATED = "\u8f6c\u6362\u65f6\u95f4"


def _fmt_time(timestamp: float) -> str:
    if not timestamp:
        return ""
    try:
        return datetime.datetime.fromtimestamp(timestamp).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    except Exception:
        return ""


class MusicAutoApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(TITLE)
        self.root.geometry("980x640")
        self.root.minsize(860, 560)

        self._song_signature = ""
        self._log_text = ""
        self._working = False

        self._build_ui()
        self.refresh()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(1000, self._periodic_refresh)

    def _build_ui(self) -> None:
        status_frame = ttk.LabelFrame(self.root, text="\u72b6\u6001")
        status_frame.pack(fill="x", padx=12, pady=(12, 8))

        self.status_var = tk.StringVar(value=STATUS_STOPPED)
        self.detail_var = tk.StringVar(value="")
        ttk.Label(status_frame, textvariable=self.status_var).pack(
            side="left", padx=12, pady=8
        )
        ttk.Label(status_frame, textvariable=self.detail_var).pack(
            side="left", padx=8, pady=8
        )

        button_frame = ttk.Frame(self.root)
        button_frame.pack(fill="x", padx=12, pady=(0, 8))

        self.start_button = ttk.Button(button_frame, text=BTN_START, command=self._start)
        self.stop_button = ttk.Button(button_frame, text=BTN_STOP, command=self._stop)
        self.once_button = ttk.Button(button_frame, text=BTN_ONCE, command=self._run_once)
        self.open_button = ttk.Button(button_frame, text=BTN_OPEN, command=self._open_output)
        self.refresh_button = ttk.Button(
            button_frame, text=BTN_REFRESH, command=self.refresh
        )

        for button in (
            self.start_button,
            self.stop_button,
            self.once_button,
            self.open_button,
            self.refresh_button,
        ):
            button.pack(side="left", padx=4)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        songs_frame = ttk.Frame(self.notebook)
        self.notebook.add(songs_frame, text=TAB_SONGS)
        self._build_songs_tab(songs_frame)

        log_frame = ttk.Frame(self.notebook)
        self.notebook.add(log_frame, text=TAB_LOG)
        self._build_log_tab(log_frame)

    def _build_songs_tab(self, parent: ttk.Frame) -> None:
        columns = ("file_name", "source", "output", "created")
        self.song_tree = ttk.Treeview(
            parent,
            columns=columns,
            show="headings",
            selectmode="browse",
        )
        self.song_tree.heading("file_name", text=COL_FILE)
        self.song_tree.heading("source", text=COL_SOURCE)
        self.song_tree.heading("output", text=COL_OUTPUT)
        self.song_tree.heading("created", text=COL_CREATED)

        self.song_tree.column("file_name", width=220, anchor="w")
        self.song_tree.column("source", width=210, anchor="w")
        self.song_tree.column("output", width=380, anchor="w")
        self.song_tree.column("created", width=150, anchor="center")

        song_scroll = ttk.Scrollbar(
            parent, orient="vertical", command=self.song_tree.yview
        )
        self.song_tree.configure(yscrollcommand=song_scroll.set)

        self.song_tree.pack(side="left", fill="both", expand=True)
        song_scroll.pack(side="right", fill="y")

    def _build_log_tab(self, parent: ttk.Frame) -> None:
        self.log_text = tk.Text(
            parent,
            wrap="none",
            state="disabled",
            font=("Menlo", 12),
        )
        log_scroll = ttk.Scrollbar(
            parent, orient="vertical", command=self.log_text.yview
        )
        self.log_text.configure(yscrollcommand=log_scroll.set)

        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

    def refresh(self) -> None:
        self._refresh_status()
        self._refresh_songs()
        self._refresh_log()

    def _periodic_refresh(self) -> None:
        if self.root.winfo_exists():
            self.refresh()
            self.root.after(1000, self._periodic_refresh)

    def _refresh_status(self) -> None:
        status = controller.get_status()
        running = bool(status.get("running"))

        if self._working:
            self.status_var.set(STATUS_WORKING)
        else:
            self.status_var.set(STATUS_RUNNING if running else STATUS_STOPPED)

        detail_parts = [
            f"\u5df2\u8f6c\u6362 {status.get('converted_count', 0)} \u9996",
            f"\u5f85\u540c\u6b65 {status.get('pending_count', 0)} \u9996",
        ]
        self.detail_var.set("  |  ".join(detail_parts))

        if self._working:
            self.start_button.configure(state="disabled")
            self.stop_button.configure(state="disabled")
            self.once_button.configure(state="disabled")
        else:
            self.start_button.configure(state="disabled" if running else "normal")
            self.stop_button.configure(state="normal" if running else "disabled")
            self.once_button.configure(state="normal")

    def _refresh_songs(self) -> None:
        tracks = controller.get_converted_tracks()
        signature = "\n".join(
            f"{item.get('source_hash', '')}|{item.get('created', 0)}"
            for item in tracks
        )
        if signature == self._song_signature:
            return

        self._song_signature = signature
        for row in self.song_tree.get_children():
            self.song_tree.delete(row)

        for item in tracks:
            self.song_tree.insert(
                "",
                "end",
                values=(
                    item.get("file_name", ""),
                    item.get("source", ""),
                    item.get("output", ""),
                    _fmt_time(item.get("created", 0)),
                ),
            )

    def _refresh_log(self) -> None:
        text = controller.get_log_tail()
        if text == self._log_text:
            return
        self._log_text = text
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", text)
        self.log_text.configure(state="disabled")

    def _start(self) -> None:
        result = controller.start_watcher()
        if not result.get("ok"):
            messagebox.showinfo(TITLE, "\u76d1\u542c\u5df2\u7ecf\u5728\u8fd0\u884c")
        self.refresh()

    def _stop(self) -> None:
        if not messagebox.askyesno(TITLE, "\u786e\u5b9a\u505c\u6b62\u76d1\u542c\uff1f"):
            return
        controller.stop_watcher()
        self.refresh()

    def _run_once(self) -> None:
        if self._working:
            return
        self._working = True
        self.refresh()

        def worker() -> None:
            result = controller.run_once()
            self.root.after(0, lambda: self._finish_run_once(result))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_run_once(self, result: dict) -> None:
        self._working = False
        if result.get("ok"):
            messagebox.showinfo(TITLE, "\u5355\u6b21\u5904\u7406\u5b8c\u6210")
        else:
            detail = result.get("stderr") or result.get("stdout") or ""
            if result.get("reason") == "already_running":
                detail = "\u76d1\u542c\u5df2\u7ecf\u5728\u8fd0\u884c"
            messagebox.showerror(
                TITLE,
                "\u5355\u6b21\u5904\u7406\u5931\u8d25\n\n" + detail[-500:],
            )
        self.refresh()

    def _open_output(self) -> None:
        result = controller.open_output_dir()
        if not result.get("ok"):
            messagebox.showerror(TITLE, "\u65e0\u6cd5\u6253\u5f00\u8f93\u51fa\u76ee\u5f55")

    def _on_close(self) -> None:
        if controller.is_running():
            if messagebox.askyesno(
                TITLE,
                "\u76d1\u542c\u4ecd\u5728\u8fd0\u884c\uff0c\u662f\u5426\u540c\u65f6\u505c\u6b62\uff1f",
            ):
                controller.stop_watcher()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    MusicAutoApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
