# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""桌面目录监视：轮询发现"新出现的文件"，等文件大小稳定后再上报。

只监视桌面**根目录**，不递归子文件夹（子文件夹正是老师最终要放的位置）。
"""
from __future__ import annotations

import os
import threading
import time

from . import config

IGNORE_SUFFIX = (
    ".tmp", ".temp", ".part", ".crdownload", ".partial", ".download",
    ".!ut", ".bak~",
)
IGNORE_PREFIX = ("~$", "~", ".", "$")


def _is_candidate(name):
    low = name.lower()
    if low == "desktop.ini" or low == "thumbs.db":
        return False
    if low.endswith(IGNORE_SUFFIX):
        return False
    # 快捷方式永远不提醒：老师桌面上通常有一大堆 .lnk
    if config.is_shortcut(name):
        return False
    for p in IGNORE_PREFIX:
        if name.startswith(p):
            return False
    return True


class DesktopWatcher(threading.Thread):
    """后台线程，轮询桌面目录。"""

    def __init__(self, desktop_path, interval=1.0, on_new_file=None,
                 on_error=None):
        super().__init__(name="DesktopWatcher", daemon=True)
        self.desktop_path = desktop_path
        self.interval = max(0.3, float(interval))
        self.on_new_file = on_new_file
        self.on_error = on_error

        self._stop_event = threading.Event()
        self._state_lock = threading.RLock()
        self.paused = False
        self._known = {}          # name -> (size, mtime)
        self._pending = {}        # name -> {"size":.., "mtime":.., "hit":int, "first":ts}
        self.primes_done = threading.Event()

    # ------------------------------------------------------------- 控制
    def stop(self):
        self._stop_event.set()

    def set_paused(self, paused):
        self.paused = bool(paused)

    def set_interval(self, interval):
        self.interval = max(0.3, float(interval))

    def rescan(self, desktop_path=None):
        """重新建立基线，同时保留仍在桌面上的待上报文件。"""
        with self._state_lock:
            path_changed = bool(
                desktop_path and desktop_path != self.desktop_path)
            if desktop_path:
                self.desktop_path = desktop_path
            previous = dict(self._known)
            current = self._snapshot(self.desktop_path)
            if path_changed or not self.primes_done.is_set():
                self._pending.clear()
            else:
                now = time.time()
                waiting = {
                    name: dict(info) for name, info in self._pending.items()
                    if name in current
                }
                for name, (size, mtime) in current.items():
                    if name not in previous and name not in waiting:
                        waiting[name] = {
                            "size": size, "mtime": mtime, "hit": 0,
                            "first": now, "notified": False,
                        }
                self._pending = waiting
            self._known = current

    def set_desktop(self, desktop_path):
        self.rescan(desktop_path)

    # ------------------------------------------------------------- 内部
    def _snapshot(self, desktop_path=None):
        desktop_path = desktop_path or self.desktop_path
        out = {}
        try:
            with os.scandir(desktop_path) as it:
                for entry in it:
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    if not _is_candidate(entry.name):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    out[entry.name] = (st.st_size, st.st_mtime)
        except Exception as e:  # noqa: BLE001
            if self.on_error:
                self.on_error(e)
        return out

    def _emit(self, desktop_path, name, size, mtime):
        path = os.path.join(desktop_path, name)
        try:
            if self.on_new_file:
                self.on_new_file(path, size, mtime)
        except Exception:  # noqa: BLE001
            pass

    def run(self):
        with self._state_lock:
            self._known = self._snapshot(self.desktop_path)
            self._pending.clear()
        self.primes_done.set()
        while not self._stop_event.wait(self.interval):
            ready = []
            with self._state_lock:
                if self.paused:
                    self._known = self._snapshot(self.desktop_path)
                    self._pending.clear()
                    continue
                desktop_path = self.desktop_path
                current = self._snapshot(desktop_path)
                now = time.time()

                # 1. 发现新名字
                for name, (size, mtime) in current.items():
                    if name not in self._known and name not in self._pending:
                        self._pending[name] = {
                            "size": size, "mtime": mtime, "hit": 0,
                            "first": now, "notified": False,
                        }

                # 2. 已消失的文件不再等待
                for name in list(self._pending.keys()):
                    if name not in current:
                        self._pending.pop(name, None)

                # 3. 稳定性判定
                for name, info in list(self._pending.items()):
                    size, mtime = current[name]
                    if (size, mtime) == (info["size"], info["mtime"]):
                        info["hit"] += 1
                    else:
                        info["size"], info["mtime"] = size, mtime
                        info["hit"] = 0

                    waited = now - info["first"]
                    stable = (info["hit"] >= 2
                              or (info["hit"] >= 1 and waited > 6))
                    give_up = waited > 300
                    if (stable and size > 0) or give_up:
                        if not info["notified"]:
                            info["notified"] = True
                            ready.append((desktop_path, name, size, mtime))
                        self._pending.pop(name, None)

                self._known = current

            # 回调可能触发文件移动或再次 rescan，必须在释放状态锁后执行。
            for item in ready:
                self._emit(*item)


def desktop_snapshot(path):
    return DesktopWatcher(path)._snapshot()
