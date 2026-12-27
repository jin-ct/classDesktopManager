# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Focused UI regression checks that do not start watchers or touch autostart."""
from __future__ import annotations

import copy
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from dsr import config, winapi  # noqa: E402

_scale = os.environ.get("DSR_TEST_SCALE")
if _scale:
    _scale_value = float(_scale)
    winapi.dpi_scale = lambda: _scale_value


class FakeApp:
    def __init__(self, root, desktop):
        self.root = root
        self.desktop = desktop
        self.downloads = ""
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.cfg.update({
            "desktop_path": desktop,
            "sound": True,
            "watch_downloads": False,
            "subjects": [config.normalize_subject(n)
                         for n in ("数学", "英语")],
        })
        self.preview = None
        self.opened_subjects = []
        self.lesson_ipc = FakeLessonIpc()

    def resolve_downloads_path(self):
        return ""

    def open_desktop(self):
        pass

    def open_subject_folder(self, subject):
        self.opened_subjects.append(subject)

    def open_settings(self):
        pass

    def toggle_pause(self):
        self.cfg["paused"] = not self.cfg.get("paused")

    def shutdown(self):
        pass

    def refresh_main(self):
        pass

    def _show(self, spec, duration=None, on_action=None):
        if self.cfg.get("disable_personification"):
            from dsr.app import plain_spec
            spec = plain_spec(spec)
        if self.cfg.get("hide_dialog_close_button"):
            spec["closable"] = False
        self.preview = (spec, duration, on_action)

    def _spawn(self, _fn, *_args, **_kwargs):
        pass

    def place_file(self, *_args, **_kwargs):
        pass


class FakeLessonIpc:
    def raw(self, _max_age):
        return None

    def status_text(self):
        return "IPC 未连接"


def main():
    winapi.set_dpi_awareness()
    import tkinter as tk
    from dsr.ui_main import HEIGHT, MIN_HEIGHT, MIN_WIDTH, MainWindow
    from dsr.ui_pick import FolderPicker
    from dsr.ui_settings import SettingsWindow
    from dsr.ui_widgets import FlatButton
    from dsr.app import App, PLAIN_COPY, plain_spec

    root = tk.Tk()
    root.withdraw()
    desktop = tempfile.mkdtemp(prefix="dsr_ui_test_")
    os.makedirs(os.path.join(desktop, "数学"))
    os.makedirs(os.path.join(desktop, "英语"))
    app = FakeApp(root, desktop)
    long_subject = "跨学科项目资料与期末复习归档文件夹示例名称"
    os.makedirs(os.path.join(desktop, long_subject))
    app.cfg["subjects"].append(config.normalize_subject(long_subject))
    failures = []

    def check(name, condition, detail=""):
        print("%-4s %s %s" % ("PASS" if condition else "FAIL", name, detail))
        if not condition:
            failures.append(name)

    check("禁用拟人化默认关闭",
          config.DEFAULTS.get("disable_personification") is False)
    check("对话框关闭按钮默认显示",
          config.DEFAULTS.get("hide_dialog_close_button") is False)
    check("禁止自动添加科目文件夹默认关闭",
          config.DEFAULTS.get(
              "prevent_auto_create_subject_folders") is False)
    check("IPC 联动默认关闭",
          config.DEFAULTS.get("classisland_ipc") is False)
    check("课时快捷方式默认关闭",
          config.DEFAULTS.get("lesson_shortcuts") is False)
    check("中性文案不含第一人称",
          all("我" not in text for text in PLAIN_COPY.values()))

    main_win = MainWindow(app)
    main_win.show()
    root.update_idletasks()
    check("主窗口允许调整大小", bool(all(main_win.win.wm_resizable())))
    check("主窗口内容可滚动", main_win.scroll.canvas.bbox("all") is not None)
    check("窗口使用共享按钮组件",
          isinstance(main_win.btn_check, FlatButton))
    displayed = list(main_win.list_subjects.get(0, "end"))
    check("超长科目名不会撑破列表",
          any(config.short_name(long_subject, 38) in text for text in displayed))
    long_idx = list(main_win._subjects).index(long_subject)
    main_win.list_subjects.selection_set(long_idx)
    main_win.list_subjects.focus_set()
    main_win.list_subjects.event_generate("<Return>")
    root.update()
    check("科目列表支持键盘打开",
          app.opened_subjects and app.opened_subjects[-1] == long_subject,
          repr(app.opened_subjects))
    main_win.win.geometry("%dx%d+0+0" % (MIN_WIDTH, MIN_HEIGHT))
    root.update()
    check("最小尺寸下底栏仍可见", bool(main_win.foot.winfo_ismapped()))
    check("最小尺寸不超过工作区",
          MIN_HEIGHT <= int((winapi.work_area()[3]
                             - winapi.work_area()[1]) * 0.92),
          "%dx%d / default height %d" % (MIN_WIDTH, MIN_HEIGHT, HEIGHT))
    before_scroll = main_win.scroll.canvas.yview()
    main_win.scroll.canvas.yview_moveto(1.0)
    root.update()
    yview = main_win.scroll.canvas.yview()
    check("最小尺寸下内容可向下滚动",
          yview[0] > before_scroll[0],
          "%r -> %r" % (before_scroll, yview))

    settings = SettingsWindow(app)
    settings.show()
    root.update_idletasks()
    check("设置页触摸拖动绑定覆盖白色卡片",
          settings.scroll._touch_drag_tag in
          settings.char_card.title_label.bindtags())
    before_touch = settings.scroll.canvas.yview()[0]
    first_card = settings.scroll.body.winfo_children()[0]
    first_card.event_generate("<ButtonPress-1>", x=40, y=80)
    first_card.event_generate("<B1-Motion>", x=40, y=60)
    first_card.event_generate("<B1-Motion>", x=40, y=20)
    first_card.event_generate("<ButtonRelease-1>", x=40, y=20)
    root.update_idletasks()
    after_touch = settings.scroll.canvas.yview()[0]
    check("设置页卡片上向上拖动可滚动",
          after_touch > before_touch,
          "%r -> %r" % (before_touch, after_touch))
    app.preview = None
    preview_btn = settings.char_preview_button
    preview_btn.event_generate("<ButtonPress-1>", x=5, y=30)
    preview_btn.event_generate("<B1-Motion>", x=5, y=10)
    preview_btn.event_generate("<B1-Motion>", x=5, y=0)
    preview_btn.event_generate("<ButtonRelease-1>", x=5, y=0)
    root.update_idletasks()
    check("设置页拖动结束不会误触按钮", app.preview is None)
    check("设置页提供 IPC 联动选项",
          settings.v_lesson_ipc.get() is False)
    check("设置页提供课时快捷方式选项",
          settings.v_lesson_shortcuts.get() is False
          and settings.v_shortcut_count.get() == 5)
    check("设置页提供快捷方式排序和可调归类窗口",
          settings.v_lesson_sort.get() is False
          and settings.v_grace.get() == 5)
    check("设置页提供管理员软链接选项",
          settings.v_symlink.get() is False)
    check("设置页提供隐藏延迟删除和自动归档额外链接选项",
          settings.v_hide_before_delete.get() is False
          and settings.v_auto_extra.get() is False)
    check("设置页提供禁止自动添加科目文件夹选项",
          settings.v_prevent_auto_create.get() is False)
    check("设置页提供 AI 地址、模型、密钥和课程校验",
          settings.v_ai_enabled.get() is False
          and settings.v_ai_url.get() == ""
          and settings.v_ai_model.get() == ""
          and settings.v_ai_key.get() == ""
          and settings.v_ai_use_suggestions.get() is True
          and settings.v_ai_auto_non_lesson.get() is False
          and settings.v_lesson_ai_verify.get() is False
          and settings.v_ai_ask_threshold.get() == 75
          and settings.v_ai_auto_move_threshold.get() == 95)
    check("设置页提供逐文件 AI 校验与独立阈值",
          settings.v_lesson_ai_verify_each_file.get() is False
          and settings.v_ai_file_ask_threshold.get() == 75)
    settings.v_sound.set(False)
    settings.show()
    check("再次聚焦不会丢弃未保存草稿", settings.v_sound.get() is False)
    check("拟人化开启时显示人物设置", bool(settings.char_box.winfo_manager()))
    settings.v_disable_personification.set(True)
    root.update()
    check("禁用拟人化后隐藏人物区域",
          not settings.char_box.winfo_manager())
    check("禁用后卡片改为中性样式标题",
          settings.char_card.title_label.cget("text") == "提示样式")
    check("禁用后仍可预览中性通知",
          bool(settings.char_preview_button.winfo_manager()))
    settings.v_disable_personification.set(False)
    root.update()
    check("关闭禁用后恢复人物区域",
          bool(settings.char_box.winfo_manager()))
    settings.hide()
    app.cfg["sound"] = True
    settings.show()
    check("重新打开设置会丢弃旧草稿", bool(settings.v_sound.get()))

    settings.v_force.set(True)
    settings.v_hide_dialog_close.set(False)
    settings.v_move.set(False)
    settings.v_open.set(False)
    settings.v_disable_personification.set(True)
    settings._preview()
    preview, _duration, _action = app.preview
    ids = [button["id"] for button in preview["buttons"]]
    check("强制归档预览反映按钮状态", ids == ["other"], str(ids))
    check("强制归档预览隐藏关闭键", preview["closable"] is False)
    preview_text = " ".join(
        [preview.get("title", ""), preview.get("hint", "")]
        + list(preview.get("body") or []))
    check("中性提示不含第一人称", "我" not in preview_text, preview_text)
    check("中性预览不绘制人物", preview.get("show_character") is False)
    check("预览后恢复临时配置",
          app.cfg.get("disable_personification") is False)

    settings.v_force.set(False)
    settings.v_hide_dialog_close.set(True)
    settings._preview()
    preview, _duration, _action = app.preview
    check("全局选项隐藏所有对话框关闭键",
          preview.get("closable") is False)
    check("预览后恢复关闭键临时配置",
          app.cfg.get("hide_dialog_close_button") is False)

    from dsr import bubbledraw
    sample = {
        "title": "老师好呀，发现一个新文件",
        "body": ["《测试.pdf》"],
        "hint": "建议归档到「数学」文件夹",
        "buttons": [{"id": "dismiss", "text": "知道了", "kind": "ghost"}],
        "character_path": None,
    }
    friendly_layout = bubbledraw.build_layout(sample, 1.0)
    plain_layout = bubbledraw.build_layout(plain_spec(sample), 1.0)
    check("中性气泡不加载人物图像", plain_layout.char_image is None)
    check("中性气泡宽度不预留人物空间",
          plain_layout.width < friendly_layout.width,
          "%d < %d" % (plain_layout.width, friendly_layout.width))

    class Ready:
        @staticmethod
        def is_set():
            return True

    class ImmediateUi:
        ready = Ready()

        @staticmethod
        def post(fn):
            fn()

    class CapturingBubbles:
        def __init__(self):
            self.spec = None

        def show(self, spec, **_kwargs):
            self.spec = spec

    integration_cfg = copy.deepcopy(app.cfg)
    integration_cfg.update({
        "disable_personification": True,
        "sound": False,
        "hide_dialog_close_button": True,
    })
    integration = App(root, integration_cfg)
    integration.ui_thread = ImmediateUi()
    integration.bubbles = CapturingBubbles()
    integration._show(sample)
    check("应用气泡入口传入无人物布局",
          integration.bubbles.spec.get("show_character") is False
          and integration.bubbles.spec.get("character_path") is None)
    integration_text = integration.bubbles.spec.get("title", "")
    check("应用气泡入口使用中性标题",
          integration_text == "发现新文件", integration_text)
    check("应用气泡入口应用全局关闭键选项",
          integration.bubbles.spec.get("closable") is False)

    picker = FolderPicker(
        app, os.path.join(desktop, "扫描件.pdf"), 100, "桌面", "office")
    picker.show()
    root.update_idletasks()
    check("选择窗口默认不选中文件夹",
          not picker.lst.curselection(), str(picker.lst.curselection()))
    check("未选择时确认按钮禁用",
          str(picker.btn_confirm.cget("state")) == "disabled")
    check("未选择时回车不会确认",
          picker._confirm_on_return() is None)
    picker._on_wheel(type("Event", (), {"delta": -120})())
    idx = list(picker._names).index("数学")
    picker.lst.selection_set(idx)
    picker._on_select()
    check("明确选择后确认按钮启用",
          str(picker.btn_confirm.cget("state")) == "normal")

    for win in (picker.win, settings.win, main_win.win):
        win.destroy()
    root.destroy()
    shutil.rmtree(desktop, ignore_errors=True)
    print("\n结果：", "全部通过" if not failures else "失败 %d 项" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
