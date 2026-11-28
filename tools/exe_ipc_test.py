# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Verify lazy helper expansion in the packaged one-file executable."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "dist", "classDesktopManager.exe")
ok = True


def check(name, condition, extra=""):
    global ok
    ok = ok and bool(condition)
    print("%-4s %s %s" % ("PASS" if condition else "FAIL", name, extra),
          flush=True)


def kill_tree(proc):
    if proc.poll() is None:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True)
    try:
        proc.wait(timeout=8)
    except Exception:
        proc.kill()
    time.sleep(0.5)


def start(exe, env, appdata, ipc_enabled):
    cfg_dir = os.path.join(appdata, "classDesktopManager")
    os.makedirs(cfg_dir, exist_ok=True)
    desktop = os.path.join(appdata, "desktop")
    os.makedirs(os.path.join(desktop, "数学"), exist_ok=True)
    cfg = {
        "version": 1,
        "desktop_path": desktop,
        "first_run": False,
        "autostart": False,
        "sound": False,
        "start_minimized": True,
        "classisland_enabled": True,
        "classisland_ipc": ipc_enabled,
        "subjects": [{"name": "数学", "keywords": ["数学"]}],
    }
    with open(os.path.join(cfg_dir, "config.json"), "w",
              encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return subprocess.Popen([exe], cwd=os.path.dirname(exe), env=env)


def main():
    if not os.path.isfile(EXE):
        print("exe 不存在：%s" % EXE, flush=True)
        return 1
    with tempfile.TemporaryDirectory(
            prefix="dsr_exe_ipc_", ignore_cleanup_errors=True) as temp:
        appdata = os.path.join(temp, "appdata")
        os.makedirs(appdata, exist_ok=True)
        env = dict(os.environ)
        env["APPDATA"] = appdata
        env["DSR_INSTANCE_SUFFIX"] = "exeipc%d" % os.getpid()
        helper_root = os.path.join(
            appdata, "classDesktopManager", "helpers",
            "classisland-ipc")

        proc = start(EXE, env, appdata, False)
        deadline = time.time() + 45
        log_path = os.path.join(
            appdata, "classDesktopManager", "logs", "app.log")
        while time.time() < deadline:
            if os.path.isfile(log_path) and proc.poll() is not None:
                break
            if os.path.isfile(log_path):
                time.sleep(2.0)
                break
            time.sleep(0.5)
        check("关闭 IPC 时 EXE 正常启动", proc.poll() is None,
              "poll=%s" % proc.poll())
        check("关闭 IPC 时不创建 helper 缓存",
              not os.path.exists(helper_root), helper_root)
        kill_tree(proc)

        proc = start(EXE, env, appdata, True)
        found = ""
        deadline = time.time() + 45
        while time.time() < deadline:
            if os.path.isdir(helper_root):
                for base, _dirs, files in os.walk(helper_root):
                    if "ClassIslandIpcHelper.exe" in files:
                        found = os.path.join(
                            base, "ClassIslandIpcHelper.exe")
                        break
            if found:
                break
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        check("开启 IPC 后才解压并准备 helper",
              bool(found) and os.path.isfile(found), found)
        kill_tree(proc)

    print("\n结果：", "全部通过" if ok else "有失败项", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
