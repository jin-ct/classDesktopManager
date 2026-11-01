# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Checks for lesson-period ownership, temporary shortcuts, and bubble UI."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from dsr import bubbledraw, config, lesson, paths  # noqa: E402
from dsr.app import App  # noqa: E402
from dsr.lesson_shortcuts import LessonShortcutManager  # noqa: E402

ok_all = True


def check(name, condition, extra=""):
    global ok_all
    ok_all = ok_all and bool(condition)
    print("%-4s %s %s" % ("PASS" if condition else "FAIL", name, extra),
          flush=True)


def at(hour, minute, second=0):
    return datetime(2026, 11, 1, hour, minute, second).timestamp()


def main():
    check("课时快捷方式默认关闭", config.DEFAULTS["lesson_shortcuts"] is False)
    check("快捷方式数量默认为 5",
          config.DEFAULTS["lesson_shortcut_count"] == 5)
    check("下次角落提醒默认勾选",
          config.DEFAULTS["lesson_compact_reminders"] is True)

    base = {
        "schema": 1,
        "state": "OnClass",
        "onClass": True,
        "subject": "数学",
        "nextSubject": "英语",
        "start": "10:00:00",
        "end": "10:40:00",
        "lastSubject": "数学",
        "lastStart": "10:00:00",
        "lastEnd": "10:40:00",
    }
    got = lesson.effective(base, now=at(10, 20))
    check("上课时段使用当前科目",
          got and got["subject"] == "数学" and got["segment"] == "class",
          repr(got))
    got = lesson.effective(dict(base, onClass=False), now=at(10, 20))
    check("计时停止后不会继续使用旧课程", got is None, repr(got))

    recess = dict(base, state="OnBreakingTime", onClass=False,
                  subject=None, start="10:40:00", end="10:50:00")
    got = lesson.effective(recess, now=at(10, 44, 59))
    check("课间前半段归上一节课",
          got and got["subject"] == "数学"
          and got["segment"] == "break_previous", repr(got))
    got = lesson.effective(recess, now=at(10, 45))
    check("课间后半段归下一节课",
          got and got["subject"] == "英语"
          and got["segment"] == "break_next", repr(got))

    after = dict(base, state="OnAfterSchool", onClass=False,
                 subject=None, start="16:00:00", end="23:59:59",
                 lastSubject="科学", lastStart="15:10:00",
                 lastEnd="15:50:00")
    got = lesson.effective(after, now=at(15, 54, 59))
    check("放学后 5 分钟内仍归最后一节",
          got and got["subject"] == "科学"
          and got["segment"] == "after_school", repr(got))
    got = lesson.effective(after, now=at(15, 55, 1))
    check("放学 5 分钟后不再归属课程", got is None, repr(got))

    temp = tempfile.mkdtemp(prefix="dsr_lesson_features_")
    try:
        old_config_path = paths.config_path
        test_config = os.path.join(temp, "config.json")
        paths.config_path = lambda: test_config
        with open(test_config, "w", encoding="utf-8") as handle:
            json.dump({
                "version": 1,
                "lesson_compact_reminders": False,
                "subjects": [config.normalize_subject("数学")],
            }, handle, ensure_ascii=False)
        migrated = config.load()
        check("旧版本不可见复选框造成关闭状态会自动恢复",
              migrated["lesson_compact_reminders"] is True
              and migrated["lesson_reminder_behavior_version"] == 2)
        with open(test_config, "w", encoding="utf-8") as handle:
            json.dump({
                "version": 1,
                "lesson_compact_reminders": False,
                "lesson_reminder_behavior_version": 2,
                "subjects": [config.normalize_subject("数学")],
            }, handle, ensure_ascii=False)
        intentional = config.load()
        check("升级后用户主动取消勾选仍会保留",
              intentional["lesson_compact_reminders"] is False)
        paths.config_path = old_config_path

        desktop = os.path.join(temp, "desktop")
        subject_dir = os.path.join(desktop, "数学")
        os.makedirs(subject_dir)
        for index, name in enumerate(("old.pdf", "middle.pdf", "new.pdf")):
            path = os.path.join(subject_dir, name)
            with open(path, "wb") as handle:
                handle.write(name.encode("utf-8"))
            stamp = at(8 + index, 0)
            os.utime(path, (stamp, stamp))
        manifest = os.path.join(temp, "lesson-shortcuts.json")
        made = []

        def fake_linker(items):
            for item in items:
                with open(item["link"], "wb") as handle:
                    handle.write(b"test shortcut")
                made.append(item)

        manager = LessonShortcutManager(
            desktop, manifest_path=manifest, runner=fake_linker)
        links = manager.refresh("数学", 2)
        names = [os.path.basename(item["link"]) for item in links]
        check("快捷方式按修改日期倒序取前 N 个",
              names == ["new.pdf.lnk", "middle.pdf.lnk"],
              repr(names))
        check("快捷方式指向科目文件夹中的原文件",
              [os.path.basename(item["target"]) for item in links]
              == ["new.pdf", "middle.pdf"], repr(links))
        check("快捷方式清单已写入",
              len(json.load(open(manifest, encoding="utf-8"))) == 2)

        manager.clear()
        check("时段结束后只清理自己创建的快捷方式",
              all(not os.path.exists(item["link"]) for item in links)
              and all(os.path.exists(os.path.join(subject_dir, name))
                      for name in ("old.pdf", "middle.pdf", "new.pdf")))

        manager = LessonShortcutManager(
            desktop, manifest_path=manifest, runner=fake_linker)
        manager.refresh("数学", 1)
        manager = LessonShortcutManager(
            desktop, manifest_path=manifest, runner=fake_linker)
        manager.clear_stale()
        check("启动时清理上次遗留的课时快捷方式",
              not any(name.endswith(".lnk") for name in os.listdir(desktop)))

        actual = LessonShortcutManager(desktop, manifest_path=manifest)
        actual_links = actual.refresh("数学", 1)
        check("PowerShell 能创建 Windows 快捷方式",
              bool(actual_links) and os.path.isfile(actual_links[0]["link"]),
              repr(actual_links))
        actual.clear()

        for name in ("测试.pdf",):
            path = os.path.join(desktop, name)
            with open(path, "wb") as handle:
                handle.write(b"auto archive")
        completed = {}
        app = App.__new__(App)
        app.cfg = dict(config.DEFAULTS)
        app.cfg.update({
            "desktop_path": desktop,
            "classisland_enabled": False,
            "lesson_compact_reminders": True,
        })
        app.desktop = desktop
        app.main_window = None
        app.watcher = None
        app.dl_watcher = None
        app._ui = lambda fn: fn()
        app._spawn = lambda *_args, **_kwargs: None
        app._claim_first_auto_archive = lambda _subject: True

        def capture(spec, duration=None, on_action=None, centered=False,
                    overlay=False, corner_override=None):
            completed.update({
                "spec": spec, "duration": duration,
                "on_action": on_action, "centered": centered,
                "overlay": overlay, "corner_override": corner_override,
            })

        app._show = capture
        app._move_file(
            os.path.join(desktop, "测试.pdf"), "数学", "桌面", True)
        expected = (
            "文件已移入桌面上对应科目文件夹，但您仍然可在「数学」课时"
            "通过桌面快捷方式打开")
        check("自动归档完成文案符合要求",
              completed["spec"]["body"] == [expected],
              repr(completed["spec"]["body"]))
        check("每个科目首次自动归档使用遮罩强提醒",
              completed["centered"] and completed["overlay"]
              and completed["duration"] == 0)
        check("首次强提醒复选框默认勾选",
              completed["spec"]["checkbox"]["checked"] is True)
        check("完成提醒提供取消归档",
              "cancel_archive" in [button["id"] for button in
                                   completed["spec"]["buttons"]])
        with open(os.path.join(desktop, "第二次.pdf"), "wb") as handle:
            handle.write(b"second auto archive")
        app._claim_first_auto_archive = lambda _subject: False
        app._move_file(
            os.path.join(desktop, "第二次.pdf"), "数学", "桌面", True)
        check("勾选后后续自动归档只在右下角提醒",
              not completed["centered"] and not completed["overlay"]
              and completed["corner_override"] == "br")
        app._undo_move(
            os.path.join(desktop, "数学", "第二次.pdf"),
            os.path.join(desktop, "第二次.pdf"), "数学")
        check("取消归档会把文件移回原位置",
              os.path.isfile(os.path.join(desktop, "第二次.pdf")))
    finally:
        shutil.rmtree(temp, ignore_errors=True)

    layout = bubbledraw.build_layout({
        "title": "归档完成",
        "body": ["文件已移入桌面上对应科目文件夹。"],
        "hint": "文件：测试.pdf",
        "checkbox": {"id": "compact", "text": "下次仅在右下角提醒",
                     "checked": True},
        "buttons": [
            {"id": "cancel_archive", "text": "取消归档", "kind": "ghost"},
            {"id": "dismiss", "text": "完成", "kind": "primary"},
        ],
        "show_character": False,
    }, 1.0)
    check("完成气泡绘制可交互复选框",
          layout.checkbox_rect[2] > layout.checkbox_rect[0]
          and layout.checkbox_checked is True)
    rendered = bubbledraw.render(layout)
    x0, y0, x1, y1 = layout.checkbox_rect
    crop = rendered.crop((x0, y0, x1, y1))
    accent = layout.accent[:3]
    raw = crop.tobytes()
    check("复选框方框实际绘制在可见区域",
          sum(1 for index in range(0, len(raw), 4)
              if tuple(raw[index:index + 3]) == accent) >= 20)
    check("完成气泡保留取消归档按钮",
          "cancel_archive" in [item[4] for item in layout.buttons])
    button_kinds = {item[4]: item[5] for item in layout.buttons}
    check("完成按钮高亮且其他按钮低亮",
          button_kinds["dismiss"] == "primary"
          and button_kinds["cancel_archive"] == "ghost")

    print("\n结果：", "全部通过" if ok_all else "有失败项")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
