# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""回归检查：科目显示名、实际路径与自动归档目录保护。"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from dsr import config  # noqa: E402
from dsr.app import App  # noqa: E402
from dsr.lesson_shortcuts import LessonShortcutManager  # noqa: E402

ok_all = True


def check(name, condition, extra=""):
    global ok_all
    ok_all = ok_all and bool(condition)
    print("%-4s %s %s" % ("PASS" if condition else "FAIL", name, extra),
          flush=True)


def make_app(desktop, subjects, prevent=False):
    app = App.__new__(App)
    app.cfg = {
        "desktop_path": desktop,
        "prevent_auto_create_subject_folders": prevent,
        "subjects": subjects,
    }
    app.desktop = desktop
    app._prepare_link_after_copy = lambda _record: False
    app._finish_archive = lambda _record: None
    return app


def write_file(path, data=b"test"):
    with open(path, "wb") as handle:
        handle.write(data)


def main():
    with tempfile.TemporaryDirectory(prefix="dsr_subject_paths_") as temp:
        desktop = os.path.join(temp, "Desktop")
        external = os.path.join(temp, "Archive", "实际数学资料")
        os.makedirs(desktop)
        os.makedirs(external)

        cfg = {
            "desktop_path": desktop,
            "subjects": [config.normalize_subject("数学")],
        }
        check("未指定路径时仍使用桌面同名文件夹",
              config.subject_path(cfg, "数学")
              == os.path.normpath(os.path.join(desktop, "数学")))

        entry = config.normalize_subject({
            "name": "数学",
            "path": external,
            "keywords": ["数学"],
        })
        check("科目配置保留独立实际路径", entry.get("path") == external,
              repr(entry))
        cfg["subjects"] = [entry]
        check("显示名与实际文件夹名分离",
              config.subject_path(cfg, "数学") == os.path.normpath(external)
              and config.subject_exists(cfg, "数学"))

        missing_cfg = {
            "desktop_path": desktop,
            "prevent_auto_create_subject_folders": True,
            "subjects": [config.normalize_subject("语文")],
        }
        app = make_app(desktop, missing_cfg["subjects"], prevent=True)
        source = os.path.join(desktop, "语文作业.docx")
        write_file(source)
        status = app._stage_move(source, "语文", "桌面", auto=True)
        check("禁止自动添加时缺失目录不移动",
              status == "missing-folder" and os.path.isfile(source)
              and not os.path.exists(os.path.join(desktop, "语文")), status)

        shown = []
        app._show = lambda spec, **_kwargs: shown.append(spec)
        silent_source = os.path.join(desktop, "语文默写.docx")
        write_file(silent_source)
        silent_status = app._move_file(
            silent_source, "语文", "桌面", auto=True)
        check("自动归档缺失目录时不显示提醒",
              silent_status == "missing-folder" and not shown
              and os.path.isfile(silent_source),
              "%s / %r" % (silent_status, shown))

        manual_status = app._stage_move(source, "语文", "桌面", auto=False)
        check("手动归档仍可按名称创建默认目录",
              manual_status == "done"
              and os.path.isfile(os.path.join(desktop, "语文", "语文作业.docx")),
              manual_status)

        custom_source = os.path.join(desktop, "数学练习.pdf")
        write_file(custom_source, b"custom")
        app = make_app(desktop, [entry], prevent=True)
        custom_status = app._stage_move(
            custom_source, "数学", "桌面", auto=True)
        check("自动归档使用手动选择的实际路径",
              custom_status == "done"
              and os.path.isfile(os.path.join(external, "数学练习.pdf")),
              custom_status)

        captured = []
        manager = LessonShortcutManager(
            desktop,
            manifest_path=os.path.join(temp, "shortcuts.json"),
            runner=lambda items: captured.extend(items),
            path_resolver=lambda subject: config.subject_path(cfg, subject))
        manager.refresh("数学", 5)
        check("课时快捷方式读取手动选择的实际路径",
              bool(captured)
              and os.path.dirname(captured[0]["target"])
              == os.path.normpath(external), repr(captured))

    print("\n结果：", "全部通过" if ok_all else "有失败项", flush=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
