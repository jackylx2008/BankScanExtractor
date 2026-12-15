"""独立桌面启动窗口，主线程负责 Tk，后台线程负责服务启动与退出。"""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

from flows.gui.browser_window import open_workbench
from flows.modules.config_loader import Settings
from flows.modules.launcher_control import LauncherControl


class LauncherWindow:
    def __init__(self, root: tk.Tk, settings: Settings, control=None, browser=open_workbench):
        self.root = root
        self.settings = settings
        self.control = control or LauncherControl(settings)
        self.browser = browser
        self.events = queue.Queue()
        self.busy = False
        self.closing = False
        self.exit_requested = False
        self.service_ready = False
        self.destroyed = False
        self.choices = [(w.key, w.name) for w in settings.workspaces] or [(settings.workspace_id, settings.workspace_name)]
        root.title("BankScanExtractor · 启动管理")
        root.minsize(520, 340)
        root.geometry("600x360")
        root.configure(background="#f5f7fa")
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Launcher.TFrame", background="#f5f7fa")
        style.configure("Launcher.TLabel", background="#f5f7fa", foreground="#355068", font=("Microsoft YaHei", 10))
        panel = ttk.Frame(root, padding=24, style="Launcher.TFrame")
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="银行流水工作台", font=("Microsoft YaHei", 18, "bold"), style="Launcher.TLabel").pack(anchor="w")
        ttk.Label(panel, text="选择资料库后启动；关闭浏览器仍可在此管理后台。", style="Launcher.TLabel").pack(anchor="w", pady=(8, 16))
        self.selector = ttk.Combobox(panel, values=[name for _, name in self.choices], state="readonly", font=("Microsoft YaHei", 10))
        self.selector.current(next(i for i, (key, _) in enumerate(self.choices) if key == settings.workspace_id))
        self.selector.pack(fill="x")
        self.selector.bind("<<ComboboxSelected>>", lambda _: self.check_status())
        self.status_text = tk.StringVar(value="尚未启动。")
        ttk.Label(panel, textvariable=self.status_text, wraplength=520, style="Launcher.TLabel").pack(anchor="w", pady=(14, 8))
        ttk.Label(panel, text="退出前请先在网页保存修改；退出将关闭本项目各资料库的后台服务，已保存数据保留。", wraplength=520, style="Launcher.TLabel").pack(anchor="w")
        actions = ttk.Frame(panel, style="Launcher.TFrame")
        actions.pack(side="bottom", fill="x", pady=(18, 0))
        self.start_button = ttk.Button(actions, text="启动", command=self.start, width=14)
        self.start_button.pack(side="left")
        self.exit_button = ttk.Button(actions, text="退出", command=self.exit, width=14)
        self.exit_button.pack(side="right")
        root.protocol("WM_DELETE_WINDOW", self.exit)
        root.update_idletasks()
        root.geometry(f"+{max(0, (root.winfo_screenwidth() - root.winfo_width()) // 2)}+{max(0, (root.winfo_screenheight() - root.winfo_height()) // 2)}")
        self.timer = root.after(100, self.poll)
        self.check_status()

    def key(self):
        return self.choices[self.selector.current()][0]

    def work(self, operation, name):
        def run():
            try:
                result = operation()
                self.events.put((name, result))
            except Exception as exc:
                self.events.put((name + "-error", str(exc)))
        threading.Thread(target=run, daemon=True).start()

    def check_status(self):
        if self.busy:
            return
        key = self.key()
        self.service_ready = False
        self.work(lambda: (key, self.control.status(key)), "status")

    def set_busy(self, value):
        self.busy = value
        self.start_button.configure(state="disabled" if value else "normal")
        self.exit_button.configure(state="disabled" if value else "normal")
        self.selector.configure(state="disabled" if value else "readonly")

    def start(self):
        if self.busy:
            return
        key = self.key()
        self.service_ready = False
        self.set_busy(True)
        self.status_text.set("正在启动工作台…")

        def launch():
            url = self.control.start(key)
            self.events.put(("started", url))
            try:
                self.browser(url)
            except Exception:
                self.events.put(("browser-error", url))
                return False
            return True
        self.work(launch, "opened")

    def exit(self):
        if self.busy and (self.closing or not self.service_ready):
            self.exit_requested = True
            if not self.closing:
                self.status_text.set("正在等待启动完成，随后退出后台服务…")
            return
        self.closing = True
        self.set_busy(True)
        self.status_text.set("正在停止后台服务，已保存的数据会保留…")
        self.work(lambda: self.control.stop_all(progress=lambda text: self.events.put(("progress", text))), "closed")

    def poll(self):
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "closed":
                self.destroyed = True
                self.root.destroy()
                return
            if kind in ("opened-error", "closed-error"):
                self.closing = False
                self.set_busy(False)
                self.status_text.set("操作失败：" + value)
                if self.exit_requested:
                    self.exit_requested = False
                    self.exit()
            elif kind == "started":
                self.service_ready = True
                self.exit_button.configure(state="normal")
                self.status_text.set("后台已启动，正在打开 HTML 操作台：" + value)
                if self.exit_requested:
                    self.exit_requested = False
                    self.exit()
            elif kind == "opened":
                if not self.closing:
                    self.set_busy(False)
                    if value:
                        self.status_text.set("后台正在运行。关闭网页后，可再次点击启动打开；退出请使用本窗口。")
            elif kind == "browser-error" and not self.closing:
                self.status_text.set("后台已启动，请手动打开：" + value)
            elif kind == "progress":
                self.status_text.set(value)
            elif kind == "status" and not self.busy and value[0] == self.key():
                self.status_text.set("已有后台正在运行，点击启动打开操作台，或点击退出关闭后台。" if value[1] else "尚未启动。")
            elif kind == "status-error" and not self.busy:
                self.status_text.set("状态读取失败：" + value)
        self.timer = self.root.after(100, self.poll)


def create_root():
    # Some Windows Python installations intermittently fail to load Tk scripts
    # during initialization. Retry briefly; a genuinely unavailable Tk still errors.
    for attempt in range(3):
        try:
            return tk.Tk()
        except tk.TclError as exc:
            if attempt == 2:
                raise RuntimeError("无法创建桌面启动窗口；请检查 Python Tk 和桌面环境，后台模式使用 --no-browser") from exc
            time.sleep(.1)


def run_launcher(settings: Settings, port: int | None = None) -> int:
    root = create_root()
    LauncherWindow(root, settings, LauncherControl(settings, port))
    root.mainloop()
    return 0
