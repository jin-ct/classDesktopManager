# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""ClassIsland official IPC helper lifecycle and state cache.

The bundled .NET helper uses ClassIsland.Shared.IPC and emits newline-delimited
JSON on stdout.  This module only starts and expands the helper after the user
enables the optional IPC integration.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import traceback
import zipfile

from . import paths, winapi

HELPER_BUNDLE = "classisland-ipc-helper.zip"
HELPER_VERSION = "2.1.0.1-3"
HELPER_EXE = "ClassIslandIpcHelper.exe"
DEFAULT_STATE_MAX_AGE = 45


def _safe_extract(archive, target):
    root = os.path.abspath(target)
    for member in archive.infolist():
        destination = os.path.abspath(os.path.join(root, member.filename))
        if os.path.commonpath((root, destination)) != root:
            raise ValueError("helper 压缩包包含非法路径：%s" % member.filename)
    archive.extractall(target)


class ClassIslandIpcClient:
    """Run the bundled helper and expose its latest validated lesson state."""

    def __init__(self, appdata_dir=None, helper_zip=None, log_fn=None,
                 on_state_change=None):
        self.appdata_dir = appdata_dir or paths.appdata_dir()
        self.helper_zip = helper_zip or paths.asset_path(HELPER_BUNDLE)
        self._log = log_fn or (lambda _msg: None)
        self._on_state_change = on_state_change

        self._lock = threading.RLock()
        self._stop_event = None
        self._thread = None
        self._proc = None
        self._connected = False
        self._state = None
        self._last_state_at = 0.0
        self._detail = "未启动"
        self._error = ""
        self._helper_dir = ""
        self._force_helper_extract = False

    def start(self):
        """Start helper preparation in the background.

        The helper archive is not expanded by this class unless this method is
        called, which the application does only when ``classisland_ipc`` is on.
        """
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event = threading.Event()
            self._connected = False
            self._state = None
            self._last_state_at = 0.0
            self._detail = "正在准备 IPC helper"
            self._error = ""
            stop_event = self._stop_event
            self._thread = threading.Thread(
                target=self._run, args=(stop_event,),
                name="classisland-ipc", daemon=True)
            self._thread.start()

    def stop(self, timeout=3.0):
        """Stop the helper. Extracted files remain cached for the next enable."""
        with self._lock:
            thread = self._thread
            stop_event = self._stop_event
            proc = self._proc
            if stop_event:
                stop_event.set()
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(2.0)
                except Exception:
                    pass
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)
        with self._lock:
            self._connected = False
            self._detail = "IPC 已停止"
            self._proc = None

    def running(self):
        thread = self._thread
        return bool(thread and thread.is_alive())

    def raw(self, max_age=DEFAULT_STATE_MAX_AGE):
        """Return the latest state when IPC is connected and fresh."""
        with self._lock:
            if not self._connected or not isinstance(self._state, dict):
                return None
            if self._last_state_at <= 0:
                return None
            if time.monotonic() - self._last_state_at > max_age:
                return None
            return dict(self._state)

    def current(self, max_age=DEFAULT_STATE_MAX_AGE):
        data = self.raw(max_age)
        if not data:
            return None
        from .lesson import effective
        return effective(data, source="ipc")

    def status_text(self):
        with self._lock:
            detail = self._detail
            error = self._error
        if error:
            first = error.splitlines()[0].strip()
            if first:
                return "%s：%s" % (detail, first[:160])
        return detail

    def helper_path(self):
        with self._lock:
            return self._helper_dir

    # ------------------------------------------------------------ worker
    def _run(self, stop_event):
        retry_delay = 2.0
        while not stop_event.is_set():
            try:
                helper_dir = self._ensure_helper(stop_event)
            except Exception as exc:
                with self._lock:
                    self._detail = "IPC helper 不可用"
                    self._error = str(exc)
                self._log("ClassIsland IPC helper 失败：%s\n%s" % (
                    exc, traceback.format_exc()))
                return
            if stop_event.is_set():
                return

            try:
                exe = os.path.join(helper_dir, HELPER_EXE)
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                with self._lock:
                    self._detail = "正在连接 ClassIsland IPC"
                    self._error = ""
                proc = subprocess.Popen(
                    [exe, "--parent-pid", str(os.getpid())],
                    cwd=helper_dir,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=flags,
                )
                with self._lock:
                    self._proc = proc
                stderr_thread = threading.Thread(
                    target=self._drain_stderr, args=(proc,),
                    name="classisland-ipc-stderr", daemon=True)
                stderr_thread.start()

                for line in proc.stdout:
                    if stop_event.is_set():
                        break
                    self._consume_line(line)
                proc.wait()
                stderr_thread.join(1.0)
            except Exception as exc:
                if isinstance(exc, PermissionError):
                    with self._lock:
                        self._force_helper_extract = True
                        self._helper_dir = ""
                with self._lock:
                    self._detail = "IPC helper 启动失败"
                    self._error = str(exc)
                self._log("ClassIsland IPC helper 启动失败：%s\n%s" % (
                    exc, traceback.format_exc()))
            finally:
                with self._lock:
                    self._proc = None
                    self._connected = False
            if stop_event.wait(retry_delay):
                return
            with self._lock:
                self._detail = "IPC helper 已退出，正在重试"

    def _drain_stderr(self, proc):
        try:
            for line in proc.stderr:
                line = line.rstrip()
                if not line:
                    continue
                with self._lock:
                    self._error = line
                self._log("ClassIsland IPC helper: %s" % line)
        except Exception:
            pass

    def _consume_line(self, line):
        try:
            data = json.loads(line)
        except Exception:
            return
        if not isinstance(data, dict) or data.get("schema") != 1:
            return
        kind = data.get("type")
        with self._lock:
            if kind == "status":
                self._connected = bool(data.get("connected"))
                self._detail = str(data.get("detail") or "")
                error = data.get("error")
                self._error = str(error or "")
            elif kind == "state":
                self._connected = True
                self._state = data
                self._last_state_at = time.monotonic()
                self._error = ""
        if kind == "state" and self._on_state_change is not None:
            try:
                self._on_state_change(dict(data))
            except Exception:
                self._log("处理课程状态变化回调失败：\n%s"
                          % traceback.format_exc())

    # ------------------------------------------------------- extraction
    def _ensure_helper(self, stop_event):
        root = os.path.join(self.appdata_dir, "helpers",
                            "classisland-ipc", HELPER_VERSION)
        exe = os.path.join(root, HELPER_EXE)
        stamp = os.path.join(root, ".bundle")
        expected = self._bundle_stamp()
        cached_allowed = not self._force_helper_extract
        if (cached_allowed and os.path.isfile(exe)
                and self._read_stamp(stamp) == expected):
            winapi.grant_current_user_access(root, recursive=True)
            try:
                with open(exe, "rb"):
                    pass
            except OSError:
                pass
            else:
                with self._lock:
                    self._helper_dir = root
                return root
        if stop_event.is_set():
            raise RuntimeError("IPC helper 启动已取消")
        if not os.path.isfile(self.helper_zip):
            raise FileNotFoundError("找不到内置 IPC helper：%s" % self.helper_zip)

        os.makedirs(os.path.dirname(root), exist_ok=True)
        try:
            temp_dir = tempfile.mkdtemp(
                prefix=".extract-%s-" % HELPER_VERSION,
                dir=os.path.dirname(root))
        except OSError:
            # A helper extracted by an elevated process may leave the shared
            # cache with an inaccessible DACL. A per-user temp extraction is
            # always available and can be retried on the next normal launch.
            temp_dir = tempfile.mkdtemp(
                prefix="dsr-classisland-helper-%s-" % HELPER_VERSION)
        try:
            with zipfile.ZipFile(self.helper_zip, "r") as archive:
                _safe_extract(archive, temp_dir)
            with open(os.path.join(temp_dir, ".bundle"), "w",
                      encoding="utf-8") as f:
                f.write(expected)
            if stop_event.is_set():
                raise RuntimeError("IPC helper 启动已取消")
            # This target is constructed under this application's own
            # AppData helper cache, never from configurable user input.
            final_root = root
            try:
                if os.path.isdir(root):
                    shutil.rmtree(root)
                os.replace(temp_dir, root)
                temp_dir = ""
            except OSError:
                # Keep the newly extracted, user-accessible copy instead of
                # failing solely because an older elevated cache is denied.
                final_root = temp_dir
                temp_dir = ""
            winapi.grant_current_user_access(final_root, recursive=True)
        finally:
            if temp_dir and os.path.isdir(temp_dir):
                shutil.rmtree(temp_dir, ignore_errors=True)
        with self._lock:
            self._force_helper_extract = False
            self._helper_dir = final_root
        self._log("ClassIsland IPC helper 已解压：%s" % final_root)
        return final_root

    def _bundle_stamp(self):
        stat = os.stat(self.helper_zip)
        return "%s:%s" % (stat.st_size, stat.st_mtime_ns)

    @staticmethod
    def _read_stamp(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return ""
