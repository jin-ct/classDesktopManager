# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later

"""多文件连续移入桌面的监视回归测试。"""
from __future__ import annotations

import contextlib
import os
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from dsr.desktopwatch import DesktopWatcher  # noqa: E402

ok_all = True


def check(name, cond, extra=""):
    global ok_all
    ok_all = ok_all and bool(cond)
    print("%-4s %s %s" % ("PASS" if cond else "FAIL", name, extra), flush=True)


def write_file(folder, name, data):
    path = os.path.join(folder, name)
    with open(path, "wb") as handle:
        handle.write(data)
    return path


def wait_for(predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.03)
    return predicate()


def test_rescan_keeps_waiting_files(folder):
    watcher = DesktopWatcher(folder, interval=0.3)
    watcher._known = watcher._snapshot()
    watcher.primes_done.set()

    write_file(folder, "first.docx", b"a" * 1024)
    watcher._known = watcher._snapshot()
    waiting = {
        "size": 1024, "mtime": os.path.getmtime(
            os.path.join(folder, "first.docx")),
        "hit": 1, "first": time.time(), "notified": False,
    }
    watcher._pending = {"first.docx": waiting}

    write_file(folder, "second.docx", b"b" * 2048)
    watcher.rescan()

    with getattr(watcher, "_state_lock", contextlib.nullcontext()):
        pending = set(watcher._pending)
    check("刷新基线保留等待中的文件", "first.docx" in pending, pending)
    check("刷新基线发现另一新文件", "second.docx" in pending, pending)


def test_rescan_during_first_notification(folder):
    emitted = []
    emitted_lock = threading.Lock()
    watcher = None

    def on_new_file(path, _size, _mtime):
        name = os.path.basename(path)
        with emitted_lock:
            emitted.append(name)
        if name == "first.docx":
            watcher.rescan()

    watcher = DesktopWatcher(
        folder, interval=0.3, on_new_file=on_new_file)
    watcher.start()
    try:
        if not watcher.primes_done.wait(2.0):
            check("监视器完成首次采样", False)
            return

        write_file(folder, "first.docx", b"a" * 1024)
        if not wait_for(
                lambda: "first.docx" in watcher._pending, 2.0):
            check("第一个文件进入稳定等待", False)
            return
        # 第一个文件尚未上报时，第二个文件已经进入桌面。
        write_file(folder, "second.docx", b"b" * 2048)
        wait_for(
            lambda: len(emitted) >= 2, 4.0)
        with emitted_lock:
            names = list(emitted)
        check("连续文件都收到监视事件",
              "first.docx" in names and "second.docx" in names, names)
    finally:
        watcher.stop()
        watcher.join(2.0)


def main():
    folder = tempfile.mkdtemp(prefix="dsr_desktopwatch_")
    try:
        test_rescan_keeps_waiting_files(folder)
        second = tempfile.mkdtemp(prefix="dsr_desktopwatch_flow_")
        try:
            test_rescan_during_first_notification(second)
        finally:
            shutil.rmtree(second, ignore_errors=True)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    print("\n结果：", "全部通过" if ok_all else "有失败项", flush=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
