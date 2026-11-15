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
import threading
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from dsr import (ai_suggest, bubbledraw, config, fileops, lesson, paths,
                 winapi)  # noqa: E402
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
    check("快捷方式排序默认关闭且课前课后窗口为 5 分钟",
          config.DEFAULTS["lesson_sort_shortcuts"] is False
          and config.DEFAULTS["lesson_period_grace_minutes"] == 5)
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
    check("上一节课后窗口归上一节课",
          got and got["subject"] == "数学"
          and got["segment"] == "pre_recess", repr(got))
    got = lesson.effective(recess, now=at(10, 45))
    check("下一节课前窗口归下一节课",
          got and got["subject"] == "英语"
          and got["segment"] == "pre_class", repr(got))
    got = lesson.effective(recess, now=at(10, 47), grace_minutes=2)
    check("课前课后窗口分钟数可调", got is None, repr(got))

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
        desktop_refreshes = []
        old_refresh_desktop = winapi.refresh_desktop
        winapi.refresh_desktop = lambda: desktop_refreshes.append(True)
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
        check("快捷方式变更后通过 Shell API 刷新桌面",
              desktop_refreshes == [True], repr(desktop_refreshes))

        links = manager.refresh("数学", 2, sort_by_modified=True)
        names = [os.path.basename(item["link"]) for item in links]
        link_times = [os.stat(item["link"]).st_mtime_ns for item in links]
        check("按修改日期排序时旧文件在前、新文件在后",
              names == ["middle.pdf.lnk", "new.pdf.lnk"]
              and link_times == sorted(link_times), repr(names))
        check("快捷方式顺序与原文件时间顺序一致",
              [os.path.basename(item["target"]) for item in links]
              == ["middle.pdf", "new.pdf"])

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
        winapi.refresh_desktop = old_refresh_desktop
        check("桌面刷新使用 Windows Shell API", winapi.refresh_desktop())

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
        app._pending_unlock = []
        app._pending_unlock_lock = threading.RLock()
        app._unlock_event = threading.Event()
        app._ai_lesson_lock = threading.RLock()
        app._ai_lesson_choices = {}
        app._ai_lesson_pending = {}
        app._ai_lesson_asking = {"lesson-1"}
        shortcut_refreshes = []
        app._refresh_active_shortcuts = lambda: shortcut_refreshes.append(True)

        def capture(spec, duration=None, on_action=None, centered=False,
                    overlay=False, corner_override=None, topmost=True,
                    closable_override=None):
            completed.update({
                "spec": spec, "duration": duration,
                "on_action": on_action, "centered": centered,
                "overlay": overlay, "corner_override": corner_override,
                "topmost": topmost, "closable_override": closable_override,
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

        old_remove_verified = fileops.remove_verified_source
        fileops.remove_verified_source = lambda _src, _target: "busy"
        locked_src = os.path.join(desktop, "锁定的文件.pdf")
        with open(locked_src, "wb") as handle:
            handle.write(b"locked file")
        before_shortcuts = len(shortcut_refreshes)
        status = app._stage_move(
            locked_src, "数学", "桌面", auto=False, notify=False)
        check("源文件被占用时保留副本并等待删除",
              status == "pending"
              and os.path.isfile(locked_src)
              and os.path.isfile(os.path.join(
                  desktop, "数学", "锁定的文件.pdf")))
        check("源文件删除前不刷新快捷方式",
              len(shortcut_refreshes) == before_shortcuts)
        fileops.remove_verified_source = old_remove_verified
        pending_record = app._pending_unlock[0]
        app._retry_pending_move(pending_record)
        check("源文件解锁后删除并刷新快捷方式",
              not os.path.exists(locked_src)
              and len(shortcut_refreshes) == before_shortcuts + 1)

        old_target = os.path.join(desktop, "数学", "同名.pdf")
        with open(old_target, "wb") as handle:
            handle.write(b"old content")
        new_src = os.path.join(desktop, "同名.pdf")
        with open(new_src, "wb") as handle:
            handle.write(b"new content")
        app._stage_move(new_src, "数学", "桌面", False, False)
        check("同名文件替换先前归档而不是生成副本",
              open(old_target, "rb").read() == b"new content"
              and not os.path.exists(new_src)
              and not os.path.exists(os.path.join(
                  desktop, "数学", "同名 (2).pdf")))
        app._show_desktop_reset("数学")
        check("桌面重置提醒位于右下角且不置顶",
              completed["spec"]["title"] == "桌面已重置"
              and "当前科目：数学" in completed["spec"]["body"]
              and completed["corner_override"] == "br"
              and completed["topmost"] is False
              and completed["closable_override"] is True
              and not completed["centered"] and not completed["overlay"])
        app._show_ai_lesson_choice(
            "lesson-1", "数学", "英语", 88)
        button_ids = [button["id"] for button in
                      completed["spec"]["buttons"]]
        primary_ids = [button["id"] for button in
                       completed["spec"]["buttons"]
                       if button["kind"] == "primary"]
        prompt_text = " ".join(
            [completed["spec"]["title"], completed["spec"]["hint"]]
            + list(completed["spec"]["body"]))
        check("AI 高把握度提示提供三个科目选项",
              button_ids == ["ai_none", "lesson_schedule", "lesson_ai"]
              and primary_ids == ["lesson_schedule", "lesson_ai"],
              repr(button_ids))
        check("AI 科目提示使用强提醒且不提及文件移动",
              completed["centered"] and completed["overlay"]
              and completed["closable_override"] is False
              and "文件" not in prompt_text and "移动" not in prompt_text)

        class PromptWindow:
            def begin_close(self):
                pass

        completed["on_action"]("lesson_ai", PromptWindow())
        check("AI 科目选择会应用到整节课",
              app._ai_lesson_choices["lesson-1"] == "英语")
        app._ai_lesson_pending["lesson-2"] = [{
            "path": os.path.join(desktop, "低把握度.pdf"),
            "size": 1,
            "kind": "office",
            "origin": "桌面",
            "reason": "",
            "schedule_subject": "数学",
        }]
        app._ai_lesson_asking.add("lesson-2")

        class LowConfidenceAI:
            def __init__(self, *_args, **_kwargs):
                pass

            def suggest(self, *_args, **_kwargs):
                return {"subject": "英语", "confidence": 70}

        old_ai_client = ai_suggest.AIClient
        ai_suggest.AIClient = LowConfidenceAI
        app._request_ai_lesson_check("lesson-2", "数学")
        ai_suggest.AIClient = old_ai_client
        check("AI 把握程度必须严格大于 70%",
              app._ai_lesson_choices["lesson-2"] is None)
        fileops.remove_verified_source = old_remove_verified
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
