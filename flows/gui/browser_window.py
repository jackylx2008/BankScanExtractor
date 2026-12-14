"""新窗口打开；Windows 只定位本次创建的目标窗口。"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path

from logging_config import get_logger

logger = get_logger(__name__)


def windows(title: str) -> set[int]:
    user = ctypes.windll.user32
    result = set()
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user.EnumWindows.argtypes = [callback_type, ctypes.c_void_p]

    def visit(hwnd, _):
        if user.IsWindowVisible(hwnd):
            length = user.GetWindowTextLengthW(hwnd)
            buffer = ctypes.create_unicode_buffer(length + 1)
            user.GetWindowTextW(hwnd, buffer, length + 1)
            if title in buffer.value:
                result.add(hwnd)
        return True

    user.EnumWindows(callback_type(visit), 0)
    return result


def open_workbench(url: str, title: str = "BankScanExtractor") -> None:
    if os.name != "nt":
        webbrowser.open(url)
        return
    candidates = [shutil.which("msedge"), shutil.which("chrome")]
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = Path(os.environ.get(var, "."))
        candidates.extend(str(base / suffix) for suffix in
                          ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"))
    browser = next((p for p in candidates if p and Path(p).is_file()), None)
    if not browser:
        webbrowser.open(url)
        return
    try:
        before = windows(title)
        subprocess.Popen([browser, "--new-window", url])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            created = windows(title) - before
            if created:
                hwnd = next(iter(created))
                from ctypes import wintypes

                class MonitorInfo(ctypes.Structure):
                    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

                user = ctypes.windll.user32
                user.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
                monitor_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                                      ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
                primary = []

                def collect(handle, dc, rect, param):
                    info = MonitorInfo()
                    info.cbSize = ctypes.sizeof(info)
                    if user.GetMonitorInfoW(handle, ctypes.byref(info)) and info.dwFlags & 1:
                        primary.append(info)
                    return True

                user.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), monitor_callback, wintypes.LPARAM]
                user.EnumDisplayMonitors(None, None, monitor_callback(collect), 0)
                if not primary:
                    logger.warning("无法获取主显示器工作区")
                    return
                user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
                user.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.BOOL]
                user.ShowWindow(hwnd, 9)
                r = primary[0].rcWork
                user.MoveWindow(hwnd, r.left, r.top, r.right - r.left, r.bottom - r.top, True)
                user.ShowWindow(hwnd, 3)
                return
            time.sleep(.2)
        logger.warning("窗口定位超时；页面仍可通过 %s 使用", url)
    except Exception:
        logger.warning("专用浏览器启动或定位失败，回退默认浏览器")
        webbrowser.open(url)
