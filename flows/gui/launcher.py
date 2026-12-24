"""独立桌面启动窗口，主线程负责 Tk，后台线程负责服务启动与退出。"""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from flows.gui.browser_window import open_workbench
from flows.modules.config_loader import Settings, Workspace
from flows.modules.launcher_control import LauncherControl
from flows.modules.workspace_manager import WorkspaceManager


class WorkspaceDialog:
    """文件选择由操作系统完成，支持为合并目标预先填写 PDF 文件名。"""
    def __init__(self, parent, manager: WorkspaceManager, original: Workspace | None, on_saved):
        self.manager, self.original, self.on_saved = manager, original, on_saved
        self.window = tk.Toplevel(parent)
        self.window.title("编辑工作空间" if original else "新建工作空间")
        self.window.transient(parent)
        self.window.grab_set()
        self.window.minsize(620, 460)
        panel = ttk.Frame(self.window, padding=20)
        panel.pack(fill="both", expand=True)
        self.name = tk.StringVar(value=original.name if original else "")
        self.directory = tk.StringVar(value=str(original.input_dir) if original else "")
        self.mode = tk.StringVar(value="files" if original and original.source_files else "folder")
        self.default = tk.BooleanVar(value=False)
        self.allow_missing = tk.BooleanVar(value=bool(original and any(not (original.input_dir / f).is_file() for f in original.source_files)))
        ttk.Label(panel, text="工作空间名称").pack(anchor="w")
        entry = ttk.Entry(panel, textvariable=self.name)
        entry.pack(fill="x", pady=(3, 12))
        ttk.Label(panel, text="PDF 来源").pack(anchor="w")
        ttk.Radiobutton(panel, text="文件夹中的全部 PDF", value="folder", variable=self.mode, command=self.update_mode).pack(anchor="w")
        ttk.Radiobutton(panel, text="指定一个或多个 PDF", value="files", variable=self.mode, command=self.update_mode).pack(anchor="w")
        row = ttk.Frame(panel)
        row.pack(fill="x", pady=(8, 6))
        ttk.Entry(row, textvariable=self.directory).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="选择文件夹…", command=self.pick_folder).pack(side="right", padx=(6, 0))
        self.file_panel = ttk.Frame(panel)
        self.file_panel.pack(fill="both", expand=True)
        ttk.Button(self.file_panel, text="选择 PDF 文件…", command=self.pick_files).pack(anchor="w")
        ttk.Label(self.file_panel, text="文件名（每行一个，仅限同一目录）").pack(anchor="w", pady=(4, 0))
        self.files = tk.Text(self.file_panel, height=4, wrap="none")
        self.files.pack(fill="both", expand=True, pady=3)
        if original:
            self.files.insert("1.0", "\n".join(original.source_files))
        self.missing_check = ttk.Checkbutton(self.file_panel, text="合并目标：允许尚未复制的 PDF", variable=self.allow_missing)
        self.missing_check.pack(anchor="w")
        self.output = tk.StringVar()
        ttk.Label(panel, text="结果保存位置").pack(anchor="w", pady=(10, 0))
        ttk.Label(panel, textvariable=self.output, wraplength=580).pack(anchor="w")
        ttk.Checkbutton(panel, text="设为默认工作空间", variable=self.default).pack(anchor="w", pady=8)
        actions = ttk.Frame(panel)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="保存", command=self.save).pack(side="right")
        ttk.Button(actions, text="取消", command=self.window.destroy).pack(side="right", padx=8)
        self.subdir = manager.read()[2]
        self.directory.trace_add("write", lambda *_: self.update_output())
        self.update_mode()
        self.update_output()
        entry.focus_set()

    def update_mode(self):
        if self.mode.get() == "folder":
            self.file_panel.pack_forget()
        else:
            # Restore immediately before the result location, rather than below the buttons.
            children = self.file_panel.master.winfo_children()
            following = children[children.index(self.file_panel) + 1]
            self.file_panel.pack(before=following, fill="both", expand=True)

    def update_output(self):
        path = self.directory.get().strip()
        if not path:
            self.output.set("选择 PDF 文件夹后自动确定")
            return
        try:
            directory = Path(path).expanduser().resolve()
            output = self.original.output_dir if self.original and directory == self.original.input_dir else directory / self.subdir
            self.output.set(str(output))
        except (OSError, ValueError):
            self.output.set("路径无效")

    def pick_folder(self):
        selected = filedialog.askdirectory(parent=self.window, initialdir=self.directory.get() or None, mustexist=True)
        if selected:
            if not self.name.get().strip():
                self.name.set(Path(selected).name)
            self.directory.set(selected)

    def pick_files(self):
        selected = filedialog.askopenfilenames(parent=self.window, initialdir=self.directory.get() or None, filetypes=[("PDF 文件", "*.pdf")])
        if not selected:
            return
        paths = [Path(path).resolve() for path in selected]
        if len({path.parent for path in paths}) != 1:
            messagebox.showerror("无法选择", "一个工作空间的 PDF 必须位于同一目录。", parent=self.window)
            return
        self.directory.set(str(paths[0].parent))
        if not self.name.get().strip():
            self.name.set(paths[0].stem if len(paths) == 1 else paths[0].parent.name)
        self.files.delete("1.0", "end")
        self.files.insert("1.0", "\n".join(path.name for path in paths))

    def save(self):
        try:
            value = self.directory.get().strip()
            if not value:
                raise ValueError("请选择 PDF 文件夹")
            directory = Path(value).expanduser().resolve()
            files = tuple(line.strip() for line in self.files.get("1.0", "end").splitlines() if line.strip()) if self.mode.get() == "files" else ()
            if self.mode.get() == "files" and not files:
                raise ValueError("请选择 PDF 文件或填写文件名")
            if self.original and (directory != self.original.input_dir or files != self.original.source_files):
                if not messagebox.askyesno("确认修改来源", "更改 PDF 来源不会搬移、清除或重新识别原资料库数据。\n更改目录可能打开其他资料库。确定继续？", parent=self.window):
                    return
            key = self.manager.save(self.name.get(), directory, files, original=self.original,
                                    make_default=self.default.get(), allow_missing=self.allow_missing.get())
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showerror("保存失败", str(exc), parent=self.window)
            return
        self.window.destroy()
        self.on_saved(key)


class LauncherWindow:
    def __init__(self, root: tk.Tk, settings: Settings, control=None, browser=open_workbench, manager=None):
        self.root = root
        self.settings = settings
        self.control = control or LauncherControl(settings)
        self.manager = manager
        self.browser = browser
        self.events = queue.Queue()
        self.busy = False
        self.closing = False
        self.exit_requested = False
        self.service_ready = False
        self.destroyed = False
        root.title("BankScanExtractor · 启动管理")
        root.minsize(680, 460)
        root.geometry("820x550")
        root.configure(background="#f5f7fa")
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Launcher.TFrame", background="#f5f7fa")
        style.configure("Launcher.TLabel", background="#f5f7fa", foreground="#355068", font=("Microsoft YaHei", 10))
        panel = ttk.Frame(root, padding=24, style="Launcher.TFrame")
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="银行流水工作台", font=("Microsoft YaHei", 18, "bold"), style="Launcher.TLabel").pack(anchor="w")
        ttk.Label(panel, text="工作空间管理", style="Launcher.TLabel").pack(anchor="w", pady=(8, 8))
        listing = ttk.Frame(panel)
        listing.pack(fill="both", expand=True)
        self.selector = ttk.Treeview(listing, columns=("name", "source", "default"), show="headings", selectmode="browse", height=6)
        self.selector.heading("name", text="工作空间")
        self.selector.heading("source", text="PDF 来源")
        self.selector.heading("default", text="默认")
        self.selector.column("name", width=330, minwidth=150)
        self.selector.column("source", width=150, minwidth=100)
        self.selector.column("default", width=65, stretch=False, anchor="center")
        scrollbar = ttk.Scrollbar(listing, orient="vertical", command=self.selector.yview)
        self.selector.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.selector.pack(side="left", fill="both", expand=True)
        self.selector.bind("<<TreeviewSelect>>", lambda _: self.check_status())
        self.selector.bind("<Double-1>", lambda _: self.start())
        management = ttk.Frame(panel, style="Launcher.TFrame")
        management.pack(fill="x", pady=(8, 0))
        self.management_buttons = []
        for label, command in (("新建…", self.create), ("编辑…", self.edit), ("移除", self.remove),
                               ("设为默认", self.set_default), ("刷新列表", self.refresh)):
            button = ttk.Button(management, text=label, command=command)
            button.pack(side="left", padx=(0, 6))
            self.management_buttons.append(button)
        self.details = tk.StringVar()
        ttk.Label(panel, textvariable=self.details, wraplength=740, style="Launcher.TLabel").pack(anchor="w", pady=(10, 0))
        self.status_text = tk.StringVar(value="尚未启动。")
        ttk.Label(panel, textvariable=self.status_text, wraplength=740, style="Launcher.TLabel").pack(anchor="w", pady=(8, 8))
        ttk.Label(panel, text="退出前请先在网页保存修改；退出将关闭本项目各资料库的后台服务。", wraplength=740, style="Launcher.TLabel").pack(anchor="w")
        actions = ttk.Frame(panel, style="Launcher.TFrame")
        actions.pack(side="bottom", fill="x", pady=(18, 0))
        self.start_button = ttk.Button(actions, text="打开工作空间", command=self.start, width=18)
        self.start_button.pack(side="left")
        self.exit_button = ttk.Button(actions, text="退出", command=self.exit, width=14)
        self.exit_button.pack(side="right")
        root.protocol("WM_DELETE_WINDOW", self.exit)
        root.update_idletasks()
        root.geometry(f"+{max(0, (root.winfo_screenwidth() - root.winfo_width()) // 2)}+{max(0, (root.winfo_screenheight() - root.winfo_height()) // 2)}")
        self.timer = root.after(100, self.poll)
        self.refresh(settings.workspace_id)

    def key(self):
        selection = self.selector.selection()
        return selection[0] if selection else None

    def selected(self):
        return next((w for w in self.choices if w.key == self.key()), None)

    def refresh(self, key=None):
        if self.busy:
            return
        key = key or self.key()
        try:
            if self.manager:
                items, default, _ = self.manager.read()
                self.settings = self.manager.settings()
                self.control.settings = self.settings
            else:
                items = self.settings.workspaces
                if not items and self.settings.workspace_id:
                    items = (Workspace(self.settings.workspace_id, self.settings.workspace_name,
                                       self.settings.input_dir, self.settings.output_dir),)
                default = self.settings.workspace_id
            self.choices = list(items)
            self.selector.delete(*self.selector.get_children())
            for item in items:
                source = f"{len(item.source_files)} 个指定 PDF" if item.source_files else "全部 PDF"
                self.selector.insert("", "end", iid=item.key, values=(item.name, source, "默认" if item.key == default else ""))
            if items:
                selected = key if key in {w.key for w in items} else default or items[0].key
                self.selector.selection_set(selected)
                self.selector.focus(selected)
                self.selector.see(selected)
            self.check_status()
        except (OSError, ValueError) as exc:
            messagebox.showerror("读取失败", str(exc), parent=self.root)

    def create(self):
        if self.manager and not self.busy:
            WorkspaceDialog(self.root, self.manager, None, self.refresh)

    def edit(self):
        if self.manager and not self.busy and self.selected():
            WorkspaceDialog(self.root, self.manager, self.selected(), self.refresh)

    def remove(self):
        item = self.selected()
        if not self.manager or self.busy or item is None:
            return
        if messagebox.askyesno("移除工作空间", f"从列表移除“{item.name}”？\n原始 PDF、流水与质证数据均不会删除。", parent=self.root):
            try:
                self.manager.remove(item)
                self.refresh()
            except (OSError, RuntimeError, ValueError) as exc:
                messagebox.showerror("移除失败", str(exc), parent=self.root)

    def set_default(self):
        if self.manager and not self.busy and self.key():
            try:
                self.manager.set_default(self.key())
                self.refresh()
            except (OSError, RuntimeError, ValueError) as exc:
                messagebox.showerror("设置失败", str(exc), parent=self.root)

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
        item = self.selected()
        self.start_button.configure(state="normal" if item else "disabled")
        for index, button in enumerate(self.management_buttons):
            button.configure(state="normal" if self.manager and (item or index in (0, 4)) else "disabled")
        if not item:
            self.details.set("")
            self.status_text.set("尚无工作空间，请点击新建。")
            return
        self.details.set(f"PDF 目录：{item.input_dir}\n结果目录：{item.output_dir}\n资料库标识：{item.key}")
        self.service_ready = False
        self.work(lambda: (key, self.control.status(key)), "status")

    def set_busy(self, value):
        self.busy = value
        self.start_button.configure(state="disabled" if value or not self.key() else "normal")
        self.exit_button.configure(state="disabled" if value else "normal")
        self.selector.state(["disabled"] if value else ["!disabled"])
        for index, button in enumerate(self.management_buttons):
            button.configure(state="disabled" if value or not self.manager or (not self.key() and index not in (0, 4)) else "normal")

    def start(self):
        if self.busy or not self.key():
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
    try:
        manager = WorkspaceManager(settings)
        settings = manager.settings(settings.workspace_id or None)
    except (OSError, RuntimeError, ValueError):
        root.destroy()
        raise
    LauncherWindow(root, settings, LauncherControl(settings, port), manager=manager)
    root.mainloop()
    return 0
