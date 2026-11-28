# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Focused checks for the optional ClassIsland IPC integration."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from dsr import lesson, paths, winapi  # noqa: E402
from dsr import classisland_ipc  # noqa: E402
from dsr.classisland_ipc import ClassIslandIpcClient  # noqa: E402

ok_all = True


def check(name, condition, extra=""):
    global ok_all
    ok_all = ok_all and bool(condition)
    print("%-4s %s %s" % ("PASS" if condition else "FAIL", name, extra),
          flush=True)


def _teacher_state(now):
    return {
        "schema": 1,
        "source": "ClassIsland.IPC",
        "updated": int(now * 1000),
        "state": "OnClass",
        "onClass": True,
        "subject": "数学",
        "nextSubject": "英语",
        "nextStart": "08:50:00",
        "nextEnd": "09:30:00",
        "start": "08:00:00",
        "end": "08:40:00",
    }


def main():
    bundle = paths.asset_path("classisland-ipc-helper.zip")
    check("helper 压缩包已内置", os.path.isfile(bundle), bundle)
    with zipfile.ZipFile(bundle) as archive:
        names = set(archive.namelist())
        helper_bytes = archive.read("ClassIslandIpcHelper.exe")
    check("helper 可执行文件在压缩包内",
          "ClassIslandIpcHelper.exe" in names)
    check("官方 IPC 程序集在压缩包内",
          "ClassIsland.Shared.IPC.dll" in names)
    check("helper 包含课间上下文缓存",
          "lastSubject".encode("utf-16le") in helper_bytes
          and "nextStart".encode("utf-16le") in helper_bytes)

    old_snapshot_path = lesson.snapshot_path
    try:
        with tempfile.TemporaryDirectory(
                prefix="dsr_ipc_test_", ignore_cleanup_errors=True) as temp:
            snapshot = os.path.join(temp, "classisland.json")
            lesson.snapshot_path = lambda: snapshot

            class FakeIpc:
                def __init__(self, state):
                    self.state = state

                def raw(self, _max_age):
                    return self.state

                def status_text(self):
                    return "IPC 未连接"

            now = time.time()
            ipc = FakeIpc(_teacher_state(now))
            cfg = {"classisland_ipc": True}
            got = lesson.current(cfg=cfg, ipc=ipc)
            check("优先使用 IPC 状态",
                  got and got["subject"] == "数学" and got["source"] == "ipc"
                  and got["start"] == "08:00:00"
                  and got["end"] == "08:40:00"
                  and got["next"] == "英语"
                  and got["nextStart"] == "08:50:00",
                  repr(got))
            live_text = lesson.describe(cfg=cfg, ipc=ipc)
            check("状态说明包含课程时间段",
                  "08:00:00–08:40:00" in live_text, live_text)

            ipc.state = None
            with open(snapshot, "w", encoding="utf-8") as f:
                json.dump(_teacher_state(now), f, ensure_ascii=False)
            got = lesson.current(cfg=cfg, ipc=ipc)
            check("IPC 不可用时回退插件快照",
                  got and got["subject"] == "数学"
                  and got["source"] == "plugin", repr(got))
            text = lesson.describe(cfg=cfg, ipc=ipc)
            check("设置页说明回退状态", "使用插件快照" in text, text)

            got = lesson.current(cfg={"classisland_ipc": False}, ipc=ipc)
            check("关闭 IPC 时继续读取插件方式",
                  got and got["source"] == "plugin", repr(got))

            appdata = os.path.join(temp, "appdata")
            state_changes = []
            client = ClassIslandIpcClient(
                appdata_dir=appdata, helper_zip=bundle,
                on_state_change=lambda data: state_changes.append(data))
            helper_root = os.path.join(appdata, "helpers", "classisland-ipc")
            check("构造时不提前解压 helper",
                  not os.path.exists(helper_root))
            client.start()
            deadline = time.monotonic() + 5.0
            exe = ""
            while time.monotonic() < deadline:
                with client._lock:
                    helper_dir = client.helper_path()
                if helper_dir:
                    candidate = os.path.join(
                        helper_dir, "ClassIslandIpcHelper.exe")
                    if os.path.isfile(candidate):
                        exe = candidate
                        break
                time.sleep(0.05)
            client.stop()
            check("启用准备路径后才解压 helper",
                  bool(exe) and os.path.isfile(exe), exe)

            fallback_appdata = os.path.join(temp, "fallback-appdata")
            fallback_client = ClassIslandIpcClient(
                appdata_dir=fallback_appdata, helper_zip=bundle)
            old_replace = classisland_ipc.os.replace
            old_grant = classisland_ipc.winapi.grant_current_user_access

            def denied_replace(_src, _dst):
                raise PermissionError("old elevated cache is denied")

            classisland_ipc.os.replace = denied_replace
            classisland_ipc.winapi.grant_current_user_access = (
                lambda *_args, **_kwargs: True)
            try:
                fallback_root = fallback_client._ensure_helper(
                    threading.Event())
            finally:
                classisland_ipc.os.replace = old_replace
                classisland_ipc.winapi.grant_current_user_access = old_grant
            canonical_root = os.path.join(
                fallback_appdata, "helpers", "classisland-ipc",
                classisland_ipc.HELPER_VERSION)
            check("旧管理员 helper 缓存拒绝访问时会解压到当前用户可用位置",
                  fallback_root != canonical_root
                  and os.path.isfile(os.path.join(
                      fallback_root, classisland_ipc.HELPER_EXE)))

            client._consume_line(json.dumps({
                "schema": 1, "type": "status", "connected": True,
                "detail": "ClassIsland 已连接", "error": None,
            }, ensure_ascii=False))
            client._consume_line(json.dumps(
                dict(_teacher_state(time.time()), type="state"),
                ensure_ascii=False))
            got = client.current()
            check("IPC 客户端解析当前课程",
                  got and got["subject"] == "数学"
                  and got["next"] == "英语", repr(got))
            check("IPC 状态变化会通知后台解锁检测",
                  state_changes and state_changes[-1]["state"] == "OnClass")
    finally:
        lesson.snapshot_path = old_snapshot_path

    print("\n结果：", "全部通过" if ok_all else "有失败项")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
