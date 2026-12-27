# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Checks for lesson-period ownership, temporary shortcuts, and bubble UI."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from dsr import (ai_suggest, bubbledraw, config, desktopview, fileops,
                 lesson, lesson_shortcuts, paths, winapi)  # noqa: E402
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
    check("软链接模式默认关闭", config.DEFAULTS["lesson_use_symlinks"] is False)
    check("隐藏延迟删除和额外链接默认关闭",
          config.DEFAULTS["hide_before_delete"] is False
          and config.DEFAULTS["lesson_auto_extra_shortcuts"] is False)
    check("AI 询问和自动归档阈值默认可调为 75/95",
          config.DEFAULTS["lesson_ai_ask_threshold"] == 75
          and config.DEFAULTS["lesson_ai_auto_move_threshold"] == 95)
    task_exe, task_args = winapi.build_launch_parts("--tray")
    task_xml = winapi._task_xml(autostart=True)
    task_script = winapi._task_script("%DSR_XML_PATH%")
    check("管理员任务计划使用最高权限和交互式登录",
          "<RunLevel>HighestAvailable</RunLevel>" in task_xml
          and "<LogonTrigger>" in task_xml and bool(task_exe)
          and "--tray" in task_args and "--tray" in task_xml)
    try:
        ET.fromstring(task_xml.encode("utf-16"))
        xml_valid = True
    except ET.ParseError:
        xml_valid = False
    check("任务计划 XML 格式有效", xml_valid)
    with tempfile.TemporaryDirectory(prefix="dsr_task_script_") as task_temp:
        task_file = os.path.join(task_temp, "task.ps1")
        with open(task_file, "w", encoding="utf-8-sig") as handle:
            handle.write(task_script)
        parser = (
            "$errors=$null; "
            "[System.Management.Automation.Language.Parser]::ParseFile("
            "$env:DSR_PS_FILE,[ref]$null,[ref]$errors)|Out-Null; "
            "if ($errors.Count) { $errors | Write-Error; exit 1 }")
        parse_env = dict(os.environ)
        parse_env["DSR_PS_FILE"] = task_file
        parsed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", parser],
            env=parse_env, capture_output=True, text=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        check("任务计划 PowerShell 脚本语法有效",
              parsed.returncode == 0, parsed.stderr[:200])
        check("任务计划注册脚本不再依赖环境变量",
              "$env:DSR_TASK" not in task_script
              and "/XML" in task_script and "/Create" in task_script)
    check("下次角落提醒默认勾选",
          config.DEFAULTS["lesson_compact_reminders"] is True)

    with tempfile.TemporaryDirectory(prefix="dsr_fileops_") as io_temp:
        acl_calls = []
        old_run_hidden = winapi._run_hidden

        class AclResult:
            returncode = 0

        winapi._run_hidden = lambda args, timeout=60: (
            acl_calls.append((list(args), timeout)) or AclResult())
        try:
            acl_ok = winapi.grant_current_user_access(
                io_temp, recursive=True)
        finally:
            winapi._run_hidden = old_run_hidden
        check("管理员创建目录会授予普通用户继承权限",
              acl_ok and len(acl_calls) == 2
              and "/setowner" in acl_calls[0][0]
              and "/grant:r" in acl_calls[1][0]
              and any(str(arg).endswith(":(OI)(CI)F")
                      for arg in acl_calls[1][0]),
              repr(acl_calls))

        source = os.path.join(io_temp, "large.bin")
        target_dir = os.path.join(io_temp, "target")
        os.makedirs(target_dir)
        target = os.path.join(target_dir, "large.bin")
        with open(source, "wb") as handle:
            handle.write(b"x" * 4096)
        winapi.set_file_readonly(source, True)
        winapi.set_file_hidden(source, True)
        fileops.copy_replace_verified(source, target)
        source_attrs = winapi.kernel32.GetFileAttributesW(source)
        signatures = (
            fileops.file_signature(source),
            fileops.file_signature(target))
        old_digest = fileops.file_digest

        def unexpected_digest(_path):
            raise AssertionError("已验证文件不应再次做全量哈希")

        fileops.file_digest = unexpected_digest
        try:
            status = fileops.remove_verified_source(
                source, target, expected_signatures=signatures)
        finally:
            fileops.file_digest = old_digest
        check("大文件重试删除不重复读取并计算 SHA-256",
              status == "removed" and not os.path.exists(source)
              and bool(source_attrs & winapi.FILE_ATTRIBUTE_READONLY)
              and bool(source_attrs & winapi.FILE_ATTRIBUTE_HIDDEN),
              status)

        replacement = os.path.join(io_temp, "replacement.bin")
        with open(replacement, "wb") as handle:
            handle.write(b"replacement")
        fileops.copy_replace_verified(replacement, target)
        check("替换只读归档文件时会先清除目标只读属性",
              open(target, "rb").read() == b"replacement")

        broken_source = os.path.join(io_temp, "broken.bin")
        with open(broken_source, "wb") as handle:
            handle.write(b"broken")
        stale_names = [
            ".broken.bin.%s.tmp" % ("a" * 32),
            ".dsr-copy-%s.tmp" % ("b" * 16),
        ]
        for name in stale_names:
            with open(os.path.join(target_dir, name), "wb") as handle:
                handle.write(b"stale")
        cleaned = fileops.cleanup_copy_temps(target_dir)
        check("启动清理能移除旧版本遗留的临时文件",
              cleaned == 2
              and not any(os.path.exists(
                  os.path.join(target_dir, name)) for name in stale_names),
              "cleaned=%s" % cleaned)
        old_copy2 = fileops.shutil.copy2

        def broken_copy2(_src, dst, **_kwargs):
            with open(dst, "wb") as handle:
                handle.write(b"partial")
            winapi.set_file_readonly(dst, True)
            raise PermissionError("copy interrupted")

        fileops.shutil.copy2 = broken_copy2
        try:
            try:
                fileops.copy_replace_verified(
                    broken_source, target, attempts=3)
            except OSError:
                pass
        finally:
            fileops.shutil.copy2 = old_copy2
        leftovers = [
            name for name in os.listdir(target_dir)
            if name.endswith(".tmp") and name.startswith(".")]
        check("复制失败不会累积多份 .tmp 临时文件",
              leftovers == [], repr(leftovers))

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
    check("OnClass 计时暂停或刚切入时仍保持当前课程",
          got and got["subject"] == "数学" and got["segment"] == "class",
          repr(got))
    got = lesson.effective(
        dict(base, onClass=False), now=at(10, 41), grace_minutes=5)
    check("离开课表时段后不会继续沿用旧课程", got is None, repr(got))
    before_bell = lesson.effective(
        dict(base, state="PrepareOnClass", onClass=False),
        now=at(9, 58), grace_minutes=5)
    just_started = lesson.effective(
        dict(base, onClass=False), now=at(10, 0, 2), grace_minutes=5)
    check("课前预备到正式上课保持同一科目与课程身份",
          before_bell and just_started
          and before_bell["subject"] == just_started["subject"] == "数学"
          and before_bell["segment"] == "pre_class"
          and just_started["segment"] == "class"
          and before_bell["window"] == just_started["window"],
          repr((before_bell, just_started)))
    first_class = dict(base, state="PrepareOnClass", onClass=False,
                       start="13:00:00", end="13:40:00")
    afternoon_got = lesson.effective(
        first_class, now=at(12, 58), grace_minutes=5)
    morning_got = lesson.effective(
        dict(first_class, start="08:00:00", end="08:40:00"),
        now=at(7, 58), grace_minutes=5)
    check("刚开机时上午/下午第一节前五分钟可识别",
          afternoon_got and morning_got
          and afternoon_got["segment"] == "pre_class"
          and morning_got["segment"] == "pre_class",
          repr((morning_got, afternoon_got)))
    no_prepare_state = {
        "schema": 1, "state": "None", "onClass": False, "subject": None,
        "nextSubject": "语文", "nextStart": "08:00:00",
        "nextEnd": "08:40:00",
    }
    got = lesson.effective(
        no_prepare_state, now=at(7, 57), grace_minutes=5)
    check("无专门课前状态时仍按下一节计划时间进入窗口",
          got and got["subject"] == "语文"
          and got["segment"] == "pre_class"
          and got["start"] == "08:00:00"
          and got["end"] == "08:40:00", repr(got))
    got = lesson.effective(
        no_prepare_state, now=at(7, 54, 59), grace_minutes=5)
    check("下一节计划窗口之外不提前归类", got is None, repr(got))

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
        hidden_temp = os.path.join(subject_dir, "~$new.pdf")
        with open(hidden_temp, "wb") as handle:
            handle.write(b"office lock")
        winapi.set_file_hidden(hidden_temp, True)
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
        desktop_sorts = []
        old_refresh_desktop = winapi.refresh_desktop
        old_sort_desktop = desktopview.sort_desktop_by_modified
        winapi.refresh_desktop = lambda: desktop_refreshes.append(True)
        desktopview.sort_desktop_by_modified = lambda ascending=True: (
            desktop_sorts.append(ascending) or True)
        links = manager.refresh("数学", 2)
        made_before_repeat = len(made)
        manager.refresh("数学", 2)
        check("重复刷新复用未变化的快捷方式而不先删后建",
              len(made) == made_before_repeat
              and all(os.path.isfile(item["link"]) for item in links),
              repr(made))
        names = [os.path.basename(item["link"]) for item in links]
        check("快捷方式按修改日期倒序取前 N 个",
              names == ["new.pdf.lnk", "middle.pdf.lnk"],
              repr(names))
        check("快捷方式指向科目文件夹中的原文件",
              [os.path.basename(item["target"]) for item in links]
              == ["new.pdf", "middle.pdf"], repr(links))
        check("隐藏临时文件不会创建链接",
              all("~$new.pdf" not in item["link"] for item in links)
              and manager.add_extra("数学", hidden_temp) is None)
        check("快捷方式清单已写入",
              len(json.load(open(manifest, encoding="utf-8"))) == 2)
        check("快捷方式变更后通过 Shell API 刷新桌面",
              desktop_refreshes == [True], repr(desktop_refreshes))
        os.remove(links[0]["link"])
        before_repair = len(made)
        manager.refresh("数学", 2)
        check("外部原因丢失的快捷方式会在对账时补回",
              os.path.isfile(links[0]["link"])
              and len(made) == before_repair + 1)
        baseline_link = links[0]["link"]
        auto_target = os.path.join(subject_dir, "auto-new.pdf")
        with open(auto_target, "wb") as handle:
            handle.write(b"auto")
        os.utime(auto_target, (at(12, 0), at(12, 0)))
        extra = manager.add_extra("数学", auto_target, False)
        check("自动归档额外链接不会重建原有链接",
              bool(extra) and os.path.isfile(baseline_link)
              and len(manager._created) == 3,
              repr(manager._created))
        preserved = manager.refresh(
            "数学", 1, preserve_extra=True)
        check("普通刷新保留额外链接且不占用前 N 个",
              os.path.isfile(extra["link"])
              and any(item.get("extra") for item in preserved)
              and len([item for item in preserved
                       if not item.get("extra")]) == 1)
        os.remove(auto_target)

        links = manager.refresh("数学", 2, sort_by_modified=True)
        names = [os.path.basename(item["link"]) for item in links]
        link_times = [os.stat(item["link"]).st_mtime_ns for item in links]
        check("按修改日期排序时旧文件在前、新文件在后",
              names == ["middle.pdf.lnk", "new.pdf.lnk"]
              and link_times == sorted(link_times), repr(names))
        check("快捷方式顺序与原文件时间顺序一致",
              [os.path.basename(item["target"]) for item in links]
              == ["middle.pdf", "new.pdf"])
        check("排序选项会调用桌面 Shell 修改日期排序",
              desktop_sorts == [True], repr(desktop_sorts))
        sort_calls = []
        old_vcall = desktopview._vcall

        def fake_vcall(pointer, index, *_types):
            def call(*args):
                column = args[1]._obj
                sort_calls.append((pointer, index, args[2], column))
                return 0
            return call

        desktopview._vcall = fake_vcall
        try:
            sort_ok = desktopview._set_modified_sort(1234, ascending=True)
        finally:
            desktopview._vcall = old_vcall
        check("Shell 排序调用正确的 IFolderView2 vtable/参数顺序",
              sort_ok and sort_calls
              and sort_calls[0][1] == 27
              and sort_calls[0][2] == 1
              and sort_calls[0][3].propkey.pid == 14
              and sort_calls[0][3].nDirection == 1,
              repr(sort_calls))

        symlink_calls = []

        def fake_symlink(target, link, target_is_directory=False):
            symlink_calls.append((target, link, target_is_directory))
            with open(link, "wb") as handle:
                handle.write(b"fake symlink")

        symlink_manager = LessonShortcutManager(
            desktop, manifest_path=os.path.join(temp, "symlinks.json"),
            use_symlinks=True, symlinker=fake_symlink)
        symlink_links = symlink_manager.refresh(
            "数学", 2, sort_by_modified=True)
        symlink_names = [
            os.path.basename(item["link"]) for item in symlink_links]
        check("软链接模式直接使用原文件名而非 .lnk",
              symlink_names == ["middle.pdf", "new.pdf"],
              repr(symlink_names))
        check("软链接按原文件目标创建",
              [os.path.basename(call[0]) for call in symlink_calls]
              == ["middle.pdf", "new.pdf"])
        old_islink = lesson_shortcuts.os.path.islink
        lesson_shortcuts.os.path.islink = os.path.lexists
        symlink_manager.clear()
        lesson_shortcuts.os.path.islink = old_islink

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
        actual_target_time = os.stat(actual_links[0]["target"]).st_mtime_ns
        actual._match_shortcut_times()
        check("Windows 上能把快捷方式时间同步为原文件时间",
              os.stat(actual_links[0]["link"]).st_mtime_ns
              == actual_target_time,
              repr((os.stat(actual_links[0]["link"]).st_mtime_ns,
                    actual_target_time)))
        actual.clear()
        winapi.refresh_desktop = old_refresh_desktop
        desktopview.sort_desktop_by_modified = old_sort_desktop
        check("桌面刷新使用 Windows Shell API", winapi.refresh_desktop())

        physics_dir = os.path.join(desktop, "物理")
        os.makedirs(physics_dir)
        for name in ("一.pdf", "二.pdf"):
            with open(os.path.join(physics_dir, name), "wb") as handle:
                handle.write(name.encode("utf-8"))
        failing_manager = LessonShortcutManager(
            desktop, manifest_path=os.path.join(temp, "failing.json"),
            runner=fake_linker)
        old_links = failing_manager.refresh("物理", 2)
        with open(os.path.join(physics_dir, "三.pdf"), "wb") as handle:
            handle.write(b"third")
        os.utime(os.path.join(physics_dir, "三.pdf"),
                 (2000000000, 2000000000))

        def fail_to_create(_items):
            raise OSError("transient COM failure")

        failing_manager._runner = fail_to_create
        after_failure = failing_manager.refresh("物理", 1)
        check("创建新快捷方式临时失败时不清掉原有可用链接",
              all(os.path.isfile(item["link"]) for item in old_links)
              and len(after_failure) >= 2
              and failing_manager.last_refresh_incomplete is True,
              repr(after_failure))
        failing_manager._runner = fake_linker
        repaired = failing_manager.refresh("物理", 1)
        check("临时失败后的下一次对账会补建新链接并清理旧链接",
              len(repaired) == 1
              and os.path.basename(repaired[0]["link"]) == "三.pdf.lnk"
              and os.path.isfile(repaired[0]["link"])
              and failing_manager.last_refresh_incomplete is False,
              repr(repaired))
        failing_manager.clear()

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
        app._on_new_file = lambda *_args, **_kwargs: None
        app._recent = {}
        app._claim_first_auto_archive = lambda _subject: True
        app._pending_unlock = []
        app._pending_unlock_lock = threading.RLock()
        app._unlock_event = threading.Event()
        app._lesson_shortcut_lock = threading.RLock()
        app._lesson_shortcut_refresh = threading.Event()
        app._ai_lesson_lock = threading.RLock()
        app._ai_lesson_choices = {}
        app._ai_lesson_pending = {}
        app._ai_lesson_asking = {"lesson-1"}
        app._ai_lesson_checked = set()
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
            "文件已移入对应科目文件夹，但您仍然可在「数学」课时"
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
        check("完成提醒的打开按钮打开文件而不是文件夹",
              next(button["text"] for button in
                   completed["spec"]["buttons"]
                   if button["id"] == "open") == "打开文件")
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
        fileops.remove_verified_source = (
            lambda _src, _target, **_kwargs: "busy")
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
        check("未识别到当前课程时不会额外刷新快捷方式",
              len(shortcut_refreshes) == before_shortcuts)
        fileops.remove_verified_source = old_remove_verified

        app.cfg["hide_before_delete"] = True
        app.cfg["classisland_enabled"] = True
        app.cfg["lesson_shortcuts"] = True
        app.cfg["lesson_auto_extra_shortcuts"] = True
        extra_adds = []

        class ExtraLinkManager:
            use_symlinks = False

            @staticmethod
            def refresh(subject, count, sort_by_modified=False,
                        preserve_extra=False):
                extra_adds.append((subject, count, sort_by_modified))
                return [{"subject": subject}]

            @staticmethod
            def add_extra(subject, target, sort_by_modified=False, limit=5):
                extra_adds.append((subject, target, sort_by_modified))
                return {"subject": subject, "target": target}

        app.lesson_shortcuts = ExtraLinkManager()
        app.lesson_ipc = None
        old_lesson_current = lesson.current
        lesson.current = lambda **_kwargs: {
            "subject": "数学", "segment": "pre_class"}
        hidden_src = os.path.join(desktop, "隐藏等待.pdf")
        with open(hidden_src, "wb") as handle:
            handle.write(b"hide and wait")
        old_remove_verified = fileops.remove_verified_source
        remove_calls = []
        fileops.remove_verified_source = (
            lambda src, target, **_kwargs:
            remove_calls.append((src, target)) or "busy")
        status = app._stage_move(
            hidden_src, "数学", "桌面", auto=True, notify=True)
        attrs = winapi.kernel32.GetFileAttributesW(hidden_src)
        check("复制校验后先隐藏原文件并延迟删除",
              status == "hidden" and not remove_calls
              and extra_adds
              and completed["spec"]["title"] == "归档完成"
              and bool(attrs & winapi.FILE_ATTRIBUTE_HIDDEN)
              and os.path.isfile(os.path.join(
                  desktop, "数学", "隐藏等待.pdf")))
        class_target = os.path.join(desktop, "数学", "上课新增.pdf")
        with open(class_target, "wb") as handle:
            handle.write(b"class link")
        lesson.current = lambda **_kwargs: {
            "subject": "数学", "segment": "class"}
        refreshes_before = sum(
            isinstance(entry[1], int) for entry in extra_adds)
        prepared = app._prepare_link_after_copy({
            "subject": "数学", "target": class_target, "auto": True})
        sync_changed = app._sync_lesson_shortcuts_once()
        refreshes_after = sum(
            isinstance(entry[1], int) for entry in extra_adds)
        check("归档后轮询线程接管同一课程状态且不重建已生成链接",
              prepared and sync_changed is False
              and refreshes_after == refreshes_before
              and any(isinstance(entry[1], str)
                      and os.path.basename(entry[1]) == "上课新增.pdf"
                      for entry in extra_adds),
              repr(extra_adds))
        lesson.current = lambda **_kwargs: {
            "subject": "数学", "segment": "pre_class"}
        hidden_record = next(
            record for record in app._pending_unlock
            if os.path.normcase(record["src"])
            == os.path.normcase(hidden_src))
        hidden_record["delete_after"] = 0
        fileops.remove_verified_source = old_remove_verified
        app._retry_pending_move(hidden_record)
        check("延迟时间结束后删除隐藏原文件",
              not os.path.exists(hidden_src))
        replaced_src = os.path.join(desktop, "替换后同名.pdf")
        with open(replaced_src, "wb") as handle:
            handle.write(b"old hidden copy")
        app._stage_move(
            replaced_src, "数学", "桌面", auto=True, notify=False)
        replaced_record = next(
            record for record in app._pending_unlock
            if os.path.normcase(record["src"])
            == os.path.normcase(replaced_src))
        os.remove(replaced_src)
        with open(replaced_src, "wb") as handle:
            handle.write(b"new user file")
        replaced_record["delete_after"] = 0
        app._retry_pending_move(replaced_record)
        replaced_attrs = winapi.kernel32.GetFileAttributesW(replaced_src)
        check("手动替换同名文件后旧清理任务不会误删新文件",
              os.path.isfile(replaced_src)
              and not (replaced_attrs & winapi.FILE_ATTRIBUTE_HIDDEN)
              and replaced_record not in app._pending_unlock)
        lesson.current = old_lesson_current
        pending_record = next(
            record for record in app._pending_unlock
            if os.path.normcase(record["src"])
            == os.path.normcase(locked_src))
        app._retry_pending_move(pending_record)
        check("源文件解锁后删除并刷新快捷方式",
              not os.path.exists(locked_src)
              and len(shortcut_refreshes) == before_shortcuts + 1)

        app.cfg["hide_before_delete"] = False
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
        check("AI 科目提示明确说明将用于文件自动移动",
              completed["centered"] and completed["overlay"]
              and completed["closable_override"] is False
              and "文件" in prompt_text and "自动移动" in prompt_text)

        class PromptWindow:
            def begin_close(self):
                pass

        completed["on_action"]("lesson_ai", PromptWindow())
        check("AI 科目选择会应用到整节课",
              app._ai_lesson_choices["lesson-1"] == "英语")
        check("AI 选择的科目也会作为本节课链接科目",
              app._shortcut_subject_for_lesson({
                  "subject": "数学", "segment": "class",
                  "window": "lesson-1",
              }) == "英语")
        app.cfg["ai_enabled"] = True
        app.cfg["lesson_ai_verify"] = True

        app._ai_lesson_checked = set()
        first_claim = app._claim_lesson_ai_check("lesson-once")
        second_claim = app._claim_lesson_ai_check("lesson-once")
        check("每节课只允许占用一次 AI 校验",
              first_claim is True and second_claim is False)

        validation_events = []
        old_move = app._move_file
        old_request_lesson = app._request_ai_lesson_check
        app._move_file = (
            lambda path, subject, origin="", auto=False:
            validation_events.append(("move", subject, auto)) or "done")
        app._request_ai_lesson_check = (
            lambda key, subject, record=None:
            validation_events.append(("ai", key, subject, record)))
        app._move_first_file_then_validate(
            os.path.join(desktop, "首份文件.pdf"), 1, "office", "桌面",
            "", {"window": "lesson-after-move", "subject": "数学"})
        app._move_file = old_move
        app._request_ai_lesson_check = old_request_lesson
        check("先完成首份文件自动归档，再发起该节课 AI 校验",
              len(validation_events) == 2
              and validation_events[0][:3] == ("move", "数学", True)
              and validation_events[1][0] == "ai"
              and validation_events[1][1] == "lesson-after-move")

        class_calls = []
        app._ai_lesson_checked = set()
        app._ai_lesson_choices = {}
        app.cfg["detect_mode"] = "all"
        app.cfg["classisland_enabled"] = True
        app.cfg["classisland_auto"] = True
        app.cfg["lesson_ai_verify"] = True
        app.lesson_ipc = None
        old_spawn = app._spawn
        old_lesson_current = lesson.current
        app._spawn = lambda fn, *args, **kwargs: class_calls.append(fn)
        app._move_first_file_then_validate = lambda *_args: None
        app._move_file = lambda *_args, **_kwargs: None
        lesson.current = lambda *_args, **_kwargs: {
            "subject": "数学", "segment": "class",
            "window": "lesson-first-only", "start": "10:00", "end": "10:40",
        }
        app._handle_new_file(
            os.path.join(desktop, "课堂第一份.pdf"), 1, 0, "桌面")
        app._handle_new_file(
            os.path.join(desktop, "课堂第二份.pdf"), 1, 0, "桌面")
        app._spawn = old_spawn
        lesson.current = old_lesson_current
        check("每节课只有首份文件调度移动后 AI 校验",
              class_calls == [
                  app._move_first_file_then_validate,
                  app._move_file,
              ], repr(class_calls))

        app._ai_lesson_pending["lesson-2"] = [{
            "path": os.path.join(desktop, "低把握度.pdf"),
            "size": 1,
            "kind": "office",
            "origin": "桌面",
            "reason": "",
            "schedule_subject": "数学",
        }]

        class LowConfidenceAI:
            def __init__(self, *_args, **_kwargs):
                pass

            def suggest(self, *_args, **_kwargs):
                return {"subject": "英语", "confidence": 70}

        old_ai_client = ai_suggest.AIClient
        ai_suggest.AIClient = LowConfidenceAI
        app._request_ai_lesson_check("lesson-2", "数学")
        ai_suggest.AIClient = old_ai_client
        check("AI 把握程度必须严格大于询问阈值",
              app._ai_lesson_choices["lesson-2"] is None)

        request_counts = []

        class CountingAI:
            def __init__(self, *_args, **_kwargs):
                pass

            def suggest(self, *_args, **_kwargs):
                request_counts.append(True)
                return {"subject": "英语", "confidence": 70}

        app._ai_lesson_choices = {}
        app._ai_lesson_asking = set()
        ai_suggest.AIClient = CountingAI
        app._request_ai_lesson_check("lesson-one-request", "数学")
        app._request_ai_lesson_check("lesson-one-request", "数学")
        ai_suggest.AIClient = old_ai_client
        check("同一节课的 AI 校验最多请求一次",
              len(request_counts) == 1)

        app.cfg["lesson_ai_auto_move_threshold"] = 95
        app._ai_lesson_pending["lesson-auto"] = [{
            "path": os.path.join(desktop, "高把握度.pdf"),
            "size": 1,
            "kind": "office",
            "origin": "桌面",
            "reason": "",
            "schedule_subject": "数学",
        }]
        spawned = []
        app._spawn = lambda fn, *args, **kwargs: spawned.append(
            (fn, args, kwargs))

        class HighConfidenceAI:
            def __init__(self, *_args, **_kwargs):
                pass

            def suggest(self, *_args, **_kwargs):
                return {"subject": "英语", "confidence": 96}

        shown = []
        old_show_ai_choice = app._show_ai_lesson_choice
        app._show_ai_lesson_choice = (
            lambda *_args: shown.append(_args))

        class MatchingAI:
            def __init__(self, *_args, **_kwargs):
                pass

            def suggest(self, *_args, **_kwargs):
                return {"subject": "数学", "confidence": 93}

        ai_suggest.AIClient = MatchingAI
        app._request_ai_lesson_check("lesson-match", "数学")
        ai_suggest.AIClient = old_ai_client
        app._show_ai_lesson_choice = old_show_ai_choice
        check("AI 科目与课表相同则不弹确认提醒",
              not shown
              and app._ai_lesson_choices.get("lesson-match") == "数学")

        relay_old = os.path.join(desktop, "数学", "待纠正.pdf")
        relay_new = os.path.join(desktop, "英语", "待纠正.pdf")
        with open(relay_old, "wb") as handle:
            handle.write(b"relay")
        relay_record = {
            "path": os.path.join(desktop, "待纠正.pdf"),
            "target": relay_old,
            "schedule_subject": "数学",
            "origin": "桌面",
            "move_status": "hidden",
        }
        relay_pending = {
            "src": relay_record["path"],
            "target": relay_old,
            "subject": "数学",
            "delete_after": 10 ** 12,
            "completion_done": True,
        }
        app._pending_unlock.append(relay_pending)
        app._move_file = old_move
        app._relocate_lesson_file(relay_record, "英语", "数学")
        check("隐藏延迟删除模式下也能把首份文件移到 AI 科目",
              os.path.isfile(relay_new)
              and not os.path.exists(relay_old)
              and relay_pending["target"] == relay_new
              and relay_pending["subject"] == "英语")
        with app._pending_unlock_lock:
            if relay_pending in app._pending_unlock:
                app._pending_unlock.remove(relay_pending)

        app._ai_lesson_choices = {}
        app._ai_lesson_asking = set()
        ai_suggest.AIClient = HighConfidenceAI
        app._request_ai_lesson_check("lesson-auto", "数学")
        ai_suggest.AIClient = old_ai_client
        check("上课时 AI 超过 95% 仍沿用原询问逻辑",
              not spawned
              and app._ai_lesson_choices.get("lesson-auto") is None
              and completed["spec"]["title"] == "确认本节课自动移动科目")

        app.cfg["lesson_ai_ask_threshold"] = 60
        app.cfg["lesson_ai_auto_move_threshold"] = 95
        app._ai_lesson_pending["lesson-ask-threshold"] = [{
            "path": os.path.join(desktop, "询问阈值.pdf"),
            "size": 1,
            "kind": "office",
            "origin": "桌面",
            "reason": "",
            "schedule_subject": "数学",
        }]
        asked = []
        old_show_ai_choice = app._show_ai_lesson_choice
        app._show_ai_lesson_choice = (
            lambda key, schedule, subject, confidence:
            asked.append((key, schedule, subject, confidence)))

        class AdjustableAskAI:
            def __init__(self, *_args, **_kwargs):
                pass

            def suggest(self, *_args, **_kwargs):
                return {"subject": "英语", "confidence": 70}

        ai_suggest.AIClient = AdjustableAskAI
        app._request_ai_lesson_check("lesson-ask-threshold", "数学")
        ai_suggest.AIClient = old_ai_client
        app._show_ai_lesson_choice = old_show_ai_choice
        check("询问阈值可在设置中调整并参与判断",
              asked == [("lesson-ask-threshold", "数学", "英语", 70)]
              and not spawned)

        app.cfg["ai_enabled"] = True
        app.cfg["ai_use_suggestions"] = True
        spawned[:] = []
        app.cfg["ai_enabled"] = False
        routed = app._route_ai_file_suggestion(
            os.path.join(desktop, "关闭AI总开关.pdf"), 1, "office",
            "桌面", "", "", True)
        check("AI 总开关关闭后不会发起任何 AI 分类请求",
              routed is False and not spawned)
        app.cfg["ai_enabled"] = True
        routed = app._route_ai_file_suggestion(
            os.path.join(desktop, "关键字命中.pdf"), 1, "office",
            "桌面", "数学", "文件名包含「数学」", False,
            keyword_subject="数学", force_ai=False)
        check("未开启自动归档时关键字命中直接提醒、不等待 AI",
              routed is False and not spawned)
        routed = app._route_ai_file_suggestion(
            os.path.join(desktop, "非上课关键字命中.pdf"), 1, "office",
            "桌面", "数学", "文件名包含「数学」", False,
            keyword_subject="数学", force_ai=True)
        check("非上课时关键字命中仍请求 AI 并等待",
              routed is True and len(spawned) == 1)
        routed = app._route_ai_file_suggestion(
            os.path.join(desktop, "历史建议.pdf"), 1, "office",
            "桌面", "数学", "与历史记录相似", True)
        check("关键字未命中时 AI 优先于历史等本地候选",
              routed is True and len(spawned) == 2)
        spawned[:] = []
        app.cfg["ai_use_suggestions"] = False
        routed = app._route_ai_file_suggestion(
            os.path.join(desktop, "关闭AI建议.pdf"), 1, "office",
            "桌面", "", "", True)
        check("关闭使用 AI 建议后不会发起 AI 分类请求",
              routed is False and not spawned)
        app.cfg["ai_use_suggestions"] = True

        captured_route = []
        old_suggest_subject = config.suggest_subject
        old_keyword_hit = config.keyword_hit
        old_route_ai_file = app._route_ai_file_suggestion
        config.suggest_subject = (
            lambda *_args, **_kwargs: ("数学", "与历史记录相似"))
        config.keyword_hit = lambda *_args, **_kwargs: ("", 0)
        app._route_ai_file_suggestion = (
            lambda *_args, **kwargs:
            captured_route.append(kwargs) or True)
        app.cfg["classisland_enabled"] = False
        app.cfg["detect_mode"] = "all"
        app.cfg["ai_auto_move_non_lesson"] = False
        app._handle_new_file(
            os.path.join(desktop, "历史相似但关键字未命中.pdf"),
            1, 0, "桌面")
        config.suggest_subject = (
            lambda *_args, **_kwargs: ("数学", "文件名包含「数学」"))
        config.keyword_hit = lambda *_args, **_kwargs: ("数学", 84)
        app._handle_new_file(
            os.path.join(desktop, "关闭归档时关键字命中.pdf"),
            1, 0, "桌面")
        app.cfg["ai_auto_move_non_lesson"] = True
        app._handle_new_file(
            os.path.join(desktop, "开启归档后关键字也等待.pdf"),
            1, 0, "桌面")
        config.suggest_subject = old_suggest_subject
        config.keyword_hit = old_keyword_hit
        app._route_ai_file_suggestion = old_route_ai_file
        check("自动归档开关决定关键字命中是否等待 AI",
              len(captured_route) == 3
              and captured_route[0].get("force_ai") is False
              and captured_route[0].get("keyword_subject") == ""
              and captured_route[1].get("force_ai") is False
              and captured_route[1].get("keyword_subject") == "数学"
              and captured_route[2].get("force_ai") is True
              and captured_route[2].get("keyword_subject") == "数学")

        app.cfg["lesson_ai_ask_threshold"] = 75
        app.cfg["lesson_ai_auto_move_threshold"] = 95
        app.cfg["ai_auto_move_non_lesson"] = False
        auto_moves = []
        app._move_file = (
            lambda path, subject, origin="", auto=False:
            auto_moves.append((path, subject, origin, auto)))

        class GenericHighConfidenceAI:
            def __init__(self, *_args, **_kwargs):
                pass

            def suggest(self, *_args, **_kwargs):
                return {"subject": "英语", "confidence": 96}

        ai_suggest.AIClient = GenericHighConfidenceAI
        app._request_ai_file_suggestion(
            os.path.join(desktop, "关闭自动归档.pdf"), 1, "office",
            "桌面", "数学", "", False, allow_auto_move=True)
        check("关闭非上课时自动归档后高把握度建议只提醒",
              not auto_moves
              and completed["spec"]["title"]
              == "老师好呀，发现一个新文件"
              and "AI 建议" in completed["spec"]["hint"]
              and "「英语」" in completed["spec"]["hint"])

        app._request_ai_file_suggestion(
            os.path.join(desktop, "关键字优先提醒.pdf"), 1, "office",
            "桌面", "数学", "文件名包含「数学」", False,
            allow_auto_move=True, keyword_subject="数学")
        check("AI 未触发自动归档时关键字科目优先提醒",
              not auto_moves
              and "关键字优先" in completed["spec"]["hint"]
              and "「数学」" in completed["spec"]["hint"])

        app.cfg["ai_auto_move_non_lesson"] = True
        app._request_ai_file_suggestion(
            os.path.join(desktop, "非上课高把握度.pdf"), 1, "office",
            "桌面", "数学", "", False, allow_auto_move=True)
        check("非上课时 AI 超过阈值会用自动归档模式移动",
              len(auto_moves) == 1
              and auto_moves[0][1] == "英语"
              and auto_moves[0][3] is True,
              repr(auto_moves))

        auto_moves[:] = []
        app._request_ai_file_suggestion(
            os.path.join(desktop, "关键字优先归档.pdf"), 1, "office",
            "桌面", "数学", "文件名包含「数学」", False,
            allow_auto_move=True, keyword_subject="数学")
        check("AI 达到阈值时自动归档到关键字科目",
              len(auto_moves) == 1
              and auto_moves[0][1] == "数学"
              and auto_moves[0][3] is True,
              repr(auto_moves))

        auto_moves[:] = []
        app._request_ai_file_suggestion(
            os.path.join(desktop, "上课高把握度.pdf"), 1, "office",
            "桌面", "数学", "", False, allow_auto_move=False)
        check("上课标记会禁止普通 AI 建议自动移动",
              not auto_moves
              and completed["spec"]["title"]
              == "老师好呀，发现一个新文件")

        app.cfg["lesson_ai_auto_move_threshold"] = 97
        app._request_ai_file_suggestion(
            os.path.join(desktop, "非上课阈值边界.pdf"), 1, "office",
            "桌面", "数学", "", False, allow_auto_move=True)
        ai_suggest.AIClient = old_ai_client
        check("非上课自动归档阈值可在设置中调整",
              not auto_moves)

        # ---- 逐文件 AI 校验：独立阈值、独立移动与双开关顺序
        saved_file_cfg = {
            key: app.cfg.get(key) for key in (
                "ai_enabled", "lesson_ai_verify",
                "lesson_ai_verify_each_file", "lesson_ai_ask_threshold",
                "lesson_ai_file_ask_threshold",
                "lesson_ai_auto_move_threshold",
                "classisland_enabled", "classisland_auto",
                "detect_mode",
            )
        }
        saved_file_move = app._move_file
        saved_file_spawn = app._spawn
        direct_spawn = lambda fn, *args, **kwargs: fn(*args, **kwargs)
        file_ai_results = []
        file_ai_calls = []

        class ScriptedFileAI:
            def __init__(self, *_args, **_kwargs):
                pass

            def suggest(self, name, *_args, **_kwargs):
                file_ai_calls.append(name)
                subject, confidence = file_ai_results.pop(0)
                return {"subject": subject, "confidence": confidence}

        def lesson_file(name, content=b"single-file-ai"):
            path = os.path.join(desktop, name)
            with open(path, "wb") as handle:
                handle.write(content)
            return path

        def clear_file_ai_state():
            app._ai_lesson_choices = {}
            app._ai_lesson_pending = {}
            app._ai_lesson_asking = set()
            app._ai_lesson_checked = set()
            app._ai_lesson_deferred = {}
            app._ai_file_pending = {}
            app._ai_file_asking = set()
            app._ai_file_checked = set()
            app._ai_file_choices = {}
            app._ai_file_subject_checked = set()

        app.cfg.update({
            "ai_enabled": True,
            "lesson_ai_verify": False,
            "lesson_ai_verify_each_file": True,
            "lesson_ai_ask_threshold": 10,
            "lesson_ai_file_ask_threshold": 80,
            "lesson_ai_auto_move_threshold": 95,
        })
        app._move_file = old_move
        app._spawn = direct_spawn
        clear_file_ai_state()
        ai_suggest.AIClient = ScriptedFileAI

        boundary_path = lesson_file("单文件阈值边界.pdf")
        file_ai_results.append(("英语", 80))
        app._move_file_then_validate_file(
            boundary_path, os.path.getsize(boundary_path), "office",
            "桌面", "", {"subject": "数学", "window": "file-boundary"},
            "数学")
        boundary_target = os.path.join(desktop, "数学", "单文件阈值边界.pdf")
        check("单文件校验先按课表移动，再用独立阈值判断（等于阈值不询问）",
              os.path.isfile(boundary_target)
              and not os.path.exists(boundary_path)
              and not app._ai_file_asking
              and completed["spec"]["title"] != "确认该文件的自动移动科目"
              and len(file_ai_calls) == 1,
              repr(file_ai_calls))

        same_path = lesson_file("单文件科目一致.pdf")
        file_ai_results.append(("数学", 5))
        app._move_file_then_validate_file(
            same_path, os.path.getsize(same_path), "office",
            "桌面", "", {"subject": "数学", "window": "file-same"},
            "数学")
        check("AI 判断文件属于当前科目时不弹窗也不移动",
              os.path.isfile(os.path.join(desktop, "数学", "单文件科目一致.pdf"))
              and not app._ai_file_asking
              and len(file_ai_calls) == 2)

        app.cfg["lesson_ai_file_ask_threshold"] = 60
        mismatch_path = lesson_file("单文件需要纠正.pdf")
        file_ai_results.append(("英语", 88))
        app._move_file_then_validate_file(
            mismatch_path, os.path.getsize(mismatch_path), "office",
            "桌面", "", {"subject": "数学", "window": "file-mismatch"},
            "数学")
        prompt_text = " ".join(
            [completed["spec"]["title"], completed["spec"]["hint"]]
            + list(completed["spec"]["body"]))
        check("单文件 AI 超过独立阈值后全屏询问该文件",
              completed["centered"] and completed["overlay"]
              and completed["closable_override"] is False
              and completed["duration"] == 0
              and "该文件" in prompt_text and "自动移动" in prompt_text
              and "数学" in prompt_text and "英语" in prompt_text
              and len(app._ai_file_asking) == 1)
        completed["on_action"]("lesson_ai", PromptWindow())
        mismatch_old = os.path.join(desktop, "数学", "单文件需要纠正.pdf")
        mismatch_new = os.path.join(desktop, "英语", "单文件需要纠正.pdf")
        check("单文件选择 AI 科目只纠正该文件且不改动整节课选择",
              os.path.isfile(mismatch_new)
              and not os.path.exists(mismatch_old)
              and not app._ai_file_asking
              and app._ai_lesson_choices == {}
              and app._shortcut_subject_for_lesson({
                  "subject": "数学", "window": "file-mismatch",
              }) == "数学")

        none_path = lesson_file("单文件选择都不是.pdf")
        file_ai_results.append(("英语", 90))
        app._move_file_then_validate_file(
            none_path, os.path.getsize(none_path), "office",
            "桌面", "", {"subject": "数学", "window": "file-none"},
            "数学")
        completed["on_action"]("ai_none", PromptWindow())
        check("单文件选择都不是会取消归档并把该文件放回桌面",
              os.path.isfile(none_path)
              and not os.path.exists(
                  os.path.join(desktop, "数学", "单文件选择都不是.pdf"))
              and open(none_path, "rb").read() == b"single-file-ai"
              and not app._ai_file_asking
              and app._ai_lesson_choices == {}
              and completed["spec"]["title"] == "已取消归档")

        clear_file_ai_state()
        file_ai_calls[:] = []
        file_ai_results[:] = []
        app.cfg.update({
            "lesson_ai_verify": True,
            "lesson_ai_verify_each_file": True,
            "lesson_ai_ask_threshold": 90,
            "lesson_ai_file_ask_threshold": 60,
            "classisland_enabled": True,
            "classisland_auto": True,
            "detect_mode": "all",
        })
        saved_first_validator = app._move_first_file_then_validate
        app._move_first_file_then_validate = (
            App._move_first_file_then_validate.__get__(app, App))
        app._move_file = old_move
        scheduled = []
        app._spawn = lambda fn, *args, **kwargs: scheduled.append(
            (fn, args, kwargs))
        lesson.current = lambda *_args, **_kwargs: {
            "subject": "数学", "segment": "class",
            "window": "both-ai-checks", "start": "10:00", "end": "10:40",
        }
        first_path = lesson_file("双校验首份.pdf")
        second_path = lesson_file("双校验次份.pdf")
        app._handle_new_file(first_path, os.path.getsize(first_path), 0, "桌面")
        app._handle_new_file(second_path, os.path.getsize(second_path), 0, "桌面")
        check("同时开启时先占用当前科目校验，后续文件等待科目结果",
              len(scheduled) == 1
              and scheduled[0][0] == app._move_first_file_then_validate
              and len(app._ai_lesson_deferred.get("both-ai-checks", [])) == 1,
              repr([item[0].__name__ for item in scheduled]))

        file_ai_results.extend([("数学", 91), ("英语", 88)])
        scheduled[0][0](*scheduled[0][1], **scheduled[0][2])
        first_archived = os.path.join(desktop, "数学", "双校验首份.pdf")
        check("科目校验通过的同一文件不会再次进入单文件校验",
              os.path.isfile(first_archived)
              and not app._ai_file_checked
              and not app._ai_file_asking
              and len(file_ai_calls) == 1
              and app._ai_lesson_choices.get("both-ai-checks") == "数学"
              and len(scheduled) == 2
              and scheduled[1][0] == app._move_file_then_validate_file)

        scheduled[1][0](*scheduled[1][1], **scheduled[1][2])
        check("后续文件按已确认的当前科目移动后逐个请求单文件校验",
              len(file_ai_calls) == 2
              and os.path.isfile(
                  os.path.join(desktop, "数学", "双校验次份.pdf"))
              and len(app._ai_file_asking) == 1
              and completed["spec"]["title"] == "确认该文件的自动移动科目")
        app._spawn = direct_spawn
        completed["on_action"]("lesson_ai", PromptWindow())
        second_archived = os.path.join(desktop, "数学", "双校验次份.pdf")
        second_corrected = os.path.join(desktop, "英语", "双校验次份.pdf")
        check("双校验下单独纠正次份文件不会改动已确认的课时科目",
              os.path.isfile(first_archived)
              and os.path.isfile(second_corrected)
              and not os.path.exists(second_archived)
              and app._ai_lesson_choices.get("both-ai-checks") == "数学"
              and app._shortcut_subject_for_lesson({
                  "subject": "数学", "window": "both-ai-checks",
              }) == "数学")

        calls_before_duplicate = len(file_ai_calls)
        app._request_ai_file_check({
            "path": first_path,
            "target": first_archived,
            "schedule_subject": "数学",
            "target_subject": "数学",
        })
        check("显式再次请求也会跳过已经校验过科目的文件",
              len(file_ai_calls) == calls_before_duplicate
              and not app._ai_file_pending)

        third_path = lesson_file("双校验第三份.pdf")
        file_ai_results.append(("数学", 99))
        app._move_file_then_validate_file(
            third_path, os.path.getsize(third_path), "office",
            "桌面", "", {"subject": "数学", "window": "both-ai-checks"},
            "数学")
        check("单文件纠正不会阻止后续文件继续逐份校验",
              len(file_ai_calls) == calls_before_duplicate + 1
              and os.path.isfile(
                  os.path.join(desktop, "数学", "双校验第三份.pdf"))
              and not app._ai_file_asking)

        ai_suggest.AIClient = old_ai_client
        app.cfg.update(saved_file_cfg)
        app._move_file = saved_file_move
        app._spawn = saved_file_spawn
        app._move_first_file_then_validate = saved_first_validator
        clear_file_ai_state()

        route_flags = []
        old_route_ai_file = app._route_ai_file_suggestion
        old_lesson_current = lesson.current
        app._route_ai_file_suggestion = (
            lambda *_args, **kwargs:
            route_flags.append((
                kwargs.get("allow_auto_move"),
                kwargs.get("force_ai"),
            )) or True)
        app.cfg["detect_mode"] = "all"
        app.cfg["classisland_enabled"] = True
        app.cfg["classisland_auto"] = False
        app.lesson_ipc = None
        lesson.current = lambda *_args, **_kwargs: {
            "subject": "数学", "segment": "class",
            "window": "class-test", "start": "10:00", "end": "10:40",
        }
        app._handle_new_file(
            os.path.join(desktop, "课堂中.pdf"), 1, 0, "桌面")
        lesson.current = lambda *_args, **_kwargs: None
        app._handle_new_file(
            os.path.join(desktop, "课堂外.pdf"), 1, 0, "桌面")
        app._route_ai_file_suggestion = old_route_ai_file
        lesson.current = old_lesson_current
        check("普通 AI 只在上课外强制等待并允许自动移动",
              route_flags == [(False, False), (True, True)],
              repr(route_flags))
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
