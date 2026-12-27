# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""设置界面。"""
from __future__ import annotations

import copy
import os
import tkinter as tk
from tkinter import messagebox, simpledialog

from . import config, lesson, paths, winapi
from .uishared import (ACCENT, BG, BORDER, CARD, MUTED, SOFT, TEXT,
                       ScrollFrame, center as _center, font as _font, px,
                       short_path)
from .ui_widgets import Card, FlatButton, PageHeader

WA = winapi.work_area()
W = min(px(620), int(WA[2] * 0.92))
H = min(px(720), int((WA[3] - WA[1]) * 0.94))

CORNERS = [("br", "右下角（推荐）"), ("bl", "左下角"),
           ("tr", "右上角"), ("tl", "左上角")]

MODES = [("smart", "智能"), ("usb", "仅 U 盘"), ("all", "所有新文件")]


class SettingsWindow:
    def __init__(self, app):
        self.app = app
        self.cfg = copy.deepcopy(app.cfg)
        self._draft_valid = False
        self.win = tk.Toplevel(app.root)
        self.win.title("设置 - %s" % paths.APP_NAME)
        self.win.configure(bg=BG)
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self.hide)
        try:
            self.win.iconbitmap(paths.asset_path("app.ico"))
        except Exception:
            pass
        self._char_imgs = []
        self._build()
        _center(self.win, W, H, bias=5)
        self.win.bind("<MouseWheel>", self._on_wheel)
        self.win.bind("<Escape>", lambda e: self.hide())
        self.win.bind("<Control-s>", lambda e: self.save())

    # ------------------------------------------------------------ 基础
    def alive(self):
        try:
            return bool(self.win.winfo_exists())
        except Exception:
            return False

    def show(self):
        if self.alive():
            if not self._draft_valid:
                self._reload_draft()
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
            self._draft_valid = True

    def hide(self):
        try:
            self._draft_valid = False
            self.win.withdraw()
        except Exception:
            pass

    def _var(self, key, default=None):
        val = self.cfg.get(key, config.DEFAULTS.get(key, default))
        if isinstance(config.DEFAULTS.get(key), bool):
            return tk.BooleanVar(value=bool(val))
        return tk.Variable(value=val)

    def _reload_draft(self):
        """Discard hidden-window edits and synchronize with the live config."""
        self.cfg = copy.deepcopy(self.app.cfg)
        values = {
            "v_autostart": ("autostart", False),
            "v_start_min": ("start_minimized", True),
            "v_close_tray": ("close_to_tray", True),
            "v_sound": ("sound", True),
            "v_move": ("show_move_button", True),
            "v_open": ("show_open_button", True),
            "v_paused": ("paused", False),
            "v_character": ("character", "teacher_f"),
            "v_corner": ("corner", "br"),
            "v_mode": ("detect_mode", "smart"),
            "v_duration": ("duration", 14),
            "v_ask": ("ask_unknown", True),
            "v_hide_before_delete": ("hide_before_delete", False),
            "v_force": ("force_archive", False),
            "v_hide_dialog_close": ("hide_dialog_close_button", False),
            "v_prevent_auto_create": (
                "prevent_auto_create_subject_folders", False),
            "v_disable_personification": (
                "disable_personification", False),
            "v_downloads": ("watch_downloads", False),
            "v_lesson": ("classisland_enabled", False),
            "v_lesson_auto": ("classisland_auto", False),
            "v_lesson_ipc": ("classisland_ipc", False),
            "v_lesson_shortcuts": ("lesson_shortcuts", False),
            "v_shortcut_count": ("lesson_shortcut_count", 5),
            "v_lesson_sort": ("lesson_sort_shortcuts", False),
            "v_auto_extra": ("lesson_auto_extra_shortcuts", False),
            "v_symlink": ("lesson_use_symlinks", False),
            "v_grace": ("lesson_period_grace_minutes", 5),
            "v_ai_enabled": ("ai_enabled", False),
            "v_ai_url": ("ai_url", ""),
            "v_ai_model": ("ai_model", ""),
            "v_ai_key": ("ai_api_key", ""),
            "v_ai_use_suggestions": ("ai_use_suggestions", True),
            "v_ai_auto_non_lesson": ("ai_auto_move_non_lesson", False),
            "v_lesson_ai_verify": ("lesson_ai_verify", False),
            "v_lesson_ai_verify_each_file": (
                "lesson_ai_verify_each_file", False),
        }
        for attr, (key, default) in values.items():
            var = getattr(self, attr, None)
            if var is not None:
                var.set(self.cfg.get(key, default))
        ask_threshold, auto_threshold = config.ai_confidence_thresholds(
            self.cfg)
        file_ask_threshold = config.ai_file_confidence_threshold(self.cfg)
        self.v_ai_ask_threshold.set(ask_threshold)
        self.v_ai_file_ask_threshold.set(file_ask_threshold)
        self.v_ai_auto_move_threshold.set(auto_threshold)
        auto_kinds = config.auto_kinds(self.cfg)
        for kind, var in self.v_kinds.items():
            var.set(kind in auto_kinds)
        self._refresh_ci_label()
        self._refresh_dl_label()
        self._reload_subjects()
        self._update_personification_ui()

    # ------------------------------------------------------------ 构建
    def _build(self):
        PageHeader(self.win, "设置",
                   "修改后记得点击底部的「保存设置」")

        wrap = ScrollFrame(self.win, bg=BG)
        wrap.pack(fill="both", expand=True, padx=px(14), pady=px(10))
        self.scroll = wrap
        wrap = wrap.body

        self.v_autostart = self._var("autostart")
        self.v_start_min = self._var("start_minimized")
        self.v_close_tray = self._var("close_to_tray")
        self.v_sound = self._var("sound")
        self.v_move = self._var("show_move_button")
        self.v_open = self._var("show_open_button")
        self.v_paused = tk.BooleanVar(value=bool(self.cfg.get("paused")))
        self.v_character = tk.StringVar(value=self.cfg.get("character", "teacher_f"))
        self.v_corner = tk.StringVar(value=self.cfg.get("corner", "br"))
        self.v_mode = tk.StringVar(value=self.cfg.get("detect_mode", "smart"))
        self.v_duration = tk.IntVar(value=int(self.cfg.get("duration") or 14))
        self.v_ask = self._var("ask_unknown")
        self.v_hide_before_delete = self._var("hide_before_delete")
        self.v_force = self._var("force_archive")
        self.v_hide_dialog_close = self._var("hide_dialog_close_button")
        self.v_prevent_auto_create = self._var(
            "prevent_auto_create_subject_folders")
        self.v_disable_personification = self._var("disable_personification")
        self.v_kinds = {}
        _cur_kinds = config.auto_kinds(self.cfg)
        for _k, _label in config.AUTO_KIND_CHOICES:
            self.v_kinds[_k] = tk.BooleanVar(value=_k in _cur_kinds)

        c1 = self._card(wrap, "常规")
        self._check(c1, "开机自动启动（登录 Windows 后自动在托盘运行）",
                    self.v_autostart)
        self._check(c1, "启动后直接最小化到系统托盘", self.v_start_min)
        self._check(c1, "关闭主窗口时最小化到托盘（不退出）", self.v_close_tray)
        self._check(c1, "弹出提醒时播放提示音", self.v_sound)
        self._check(c1, "暂停所有提醒", self.v_paused)
        self._check(
            c1, "移动后先隐藏原文件，等待 3 秒再删除",
            self.v_hide_before_delete)
        tk.Label(
            c1,
            text="复制和 SHA-256 校验完成后立即隐藏原文件并创建链接；"
                 "若文件仍被占用，会在后台继续等待后删除。",
            bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
            wraplength=px(540)).pack(anchor="w", padx=px(14),
                                      pady=(0, px(6)))
        self._check(c1, "强制要求归档（去掉「稍后处理」与气泡右上角关闭键）",
                    self.v_force)
        tk.Label(c1,
                 text="开启后归档提醒不会自动消失，必须选一个科目文件夹；"
                      "关闭后恢复「稍后处理」；关闭键还取决于下方的全局选项。",
                 bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
                 wraplength=px(540)).pack(anchor="w", padx=px(14),
                                           pady=(0, px(6)))

        self._check(c1, "对话框不显示右上角关闭按钮",
                    self.v_hide_dialog_close)
        tk.Label(c1,
                 text="开启后所有提醒对话框都会隐藏右上角的关闭按钮；"
                      "对话框仍可按设定时长自动消失，也可以使用其中的操作按钮。",
                 bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
                 wraplength=px(540)).pack(anchor="w", padx=px(14),
                                           pady=(0, px(6)))
                                           
        self._check(c1, "禁用拟人化（隐藏人物图像，并使用中性提示文字）",
                    self.v_disable_personification)
        tk.Label(c1,
                 text="开启后使用简洁通知样式，不显示人物立绘、对话尾巴或"
                      "第一人称表达。「提示人物」选择区会暂时隐藏，关闭后恢复。",
                 bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
                 wraplength=px(540)).pack(anchor="w", padx=px(14),
                                           pady=(0, px(6)))

        c2 = self._card(wrap, "提醒方式")
        row = tk.Frame(c2, bg=CARD)
        row.pack(fill="x", padx=px(14), pady=(px(2), px(6)))
        tk.Label(row, text="检测范围", bg=CARD, fg=TEXT, font=_font(10),
                 width=9, anchor="w").pack(side="left")
        for val, text in MODES:
            tk.Radiobutton(row, text=text, value=val, variable=self.v_mode,
                           bg=CARD, fg=TEXT, font=_font(10), anchor="w",
                           activebackground=CARD, selectcolor="#FFFFFF",
                           highlightthickness=0,
                           cursor="hand2").pack(side="left", padx=(0, px(10)))

        row = tk.Frame(c2, bg=CARD)
        row.pack(fill="x", padx=px(14), pady=px(4))
        tk.Label(row, text="气泡位置", bg=CARD, fg=TEXT, font=_font(10),
                 width=9, anchor="w").pack(side="left")
        for val, text in CORNERS:
            tk.Radiobutton(row, text=text, value=val, variable=self.v_corner,
                           bg=CARD, fg=TEXT, font=_font(10),
                           activebackground=CARD, selectcolor="#FFFFFF",
                           highlightthickness=0,
                           cursor="hand2").pack(side="left", padx=(0, px(8)))

        row = tk.Frame(c2, bg=CARD)
        row.pack(fill="x", padx=px(14), pady=(px(4), px(2)))
        tk.Label(row, text="停留时长", bg=CARD, fg=TEXT, font=_font(10),
                 width=9, anchor="w").pack(side="left")
        self.lbl_dur = tk.Label(row, text="%d 秒" % self.v_duration.get(),
                                bg=CARD, fg=ACCENT, font=_font(10, True), width=6)
        self.lbl_dur.pack(side="right")
        tk.Scale(row, from_=5, to=60, orient="horizontal",
                 variable=self.v_duration, bg=CARD, fg=TEXT, font=_font(8),
                 highlightthickness=0, bd=0, showvalue=False,
                 activebackground=ACCENT, troughcolor="#E3EAF3",
                 length=px(340), command=self._on_dur).pack(
            side="left", fill="x", expand=True)

        row = tk.Frame(c2, bg=CARD)
        row.pack(fill="x", padx=px(14), pady=(px(4), px(10)))
        self._check(row, "气泡里显示「移动到科目文件夹」按钮", self.v_move,
                    side="left")
        self._check(row, "显示「放置在其他文件夹」按钮", self.v_open, side="left")

        # ---- 下载文件夹
        c_dl = self._card(wrap, "下载文件夹")
        self.v_downloads = self._var("watch_downloads")
        self._check(c_dl, "同时监视下载文件夹（默认关闭）", self.v_downloads)
        tk.Label(c_dl,
                 text="开启后，新下载的文件会像桌面文件一样弹出归档提醒。"
                      "Windows 的下载位置改过也能自动找到；找不到时可以手动指定。",
                 bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
                 wraplength=px(540)).pack(anchor="w", padx=px(14),
                                           pady=(0, px(6)))
        dlrow = tk.Frame(c_dl, bg=CARD)
        dlrow.pack(fill="x", padx=px(14), pady=(0, px(12)))
        tk.Label(dlrow, text="下载目录", bg=CARD, fg=TEXT, font=_font(9),
                 width=8, anchor="w").pack(side="left")
        self.lbl_dl = tk.Label(dlrow, text="", bg=CARD, fg=TEXT, font=_font(9),
                               anchor="w", justify="left")
        self.lbl_dl.pack(side="left", fill="x", expand=True)
        FlatButton(dlrow, "更改…", self._pick_downloads).pack(side="right")
        FlatButton(dlrow, "自动定位", self._use_auto_downloads).pack(
            side="right", padx=px(6))
        self._refresh_dl_label()

        # ---- ClassIsland 课程联动
        c_ci = self._card(wrap, "ClassIsland 课程联动")
        self.v_lesson = self._var("classisland_enabled")
        self._check(c_ci, "按 ClassIsland 当前课程建议归档科目（默认关闭）",
                    self.v_lesson)
        self.v_lesson_ipc = self._var("classisland_ipc")
        self._check(c_ci, "使用 IPC 联动 ClassIsland（无需安装插件）",
                    self.v_lesson_ipc)
        self.v_lesson_auto = self._var("classisland_auto")
        self._check(c_ci, "上课时直接归档到对应科目文件夹，不再弹气泡",
                    self.v_lesson_auto)
        self.v_lesson_shortcuts = self._var("lesson_shortcuts")
        self._check(
            c_ci,
            "上课时为对应科目中修改日期最新的文件创建桌面快捷方式",
            self.v_lesson_shortcuts)
        shortcut_row = tk.Frame(c_ci, bg=CARD)
        shortcut_row.pack(fill="x", padx=px(14), pady=(px(2), px(4)))
        tk.Label(shortcut_row, text="创建前", bg=CARD, fg=TEXT,
                 font=_font(9)).pack(side="left")
        self.v_shortcut_count = tk.IntVar(
            value=int(self.cfg.get("lesson_shortcut_count") or 5))
        tk.Spinbox(
            shortcut_row, from_=1, to=50, width=5,
            textvariable=self.v_shortcut_count, justify="center",
            font=_font(9), bg=SOFT, fg=TEXT, relief="flat",
            highlightthickness=0).pack(side="left", padx=px(6))
        tk.Label(shortcut_row, text="个（按修改日期从新到旧排序）",
                 bg=CARD, fg=MUTED, font=_font(9)).pack(side="left")
        self.v_lesson_sort = self._var("lesson_sort_shortcuts")
        self._check(
            c_ci, "快捷方式创建后按修改日期排序（新日期在后）",
            self.v_lesson_sort)
        self.v_auto_extra = self._var("lesson_auto_extra_shortcuts")
        self._check(
            c_ci, "上课时自动移动的文件使用额外快捷方式（不计入前 N 个）",
            self.v_auto_extra)
        self.v_symlink = self._var("lesson_use_symlinks")
        self._check(
            c_ci, "创建软链接而不是快捷方式（需要管理员权限）",
            self.v_symlink)
        tk.Label(
            c_ci,
            text="开启后会注册最高权限的任务计划项，并通过它重启软件。首次配置"
                 "若权限不足可能显示一次 UAC；之后开机启动和重启均由任务计划"
                 "程序执行。软链接需要与目标文件位于同一卷。",
            bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
            wraplength=px(540)).pack(anchor="w", padx=px(14),
                                      pady=(0, px(6)))
        grace_row = tk.Frame(c_ci, bg=CARD)
        grace_row.pack(fill="x", padx=px(14), pady=(px(2), px(4)))
        tk.Label(grace_row, text="每节课前 / 课后归类窗口", bg=CARD,
                 fg=TEXT, font=_font(9)).pack(side="left")
        self.v_grace = tk.IntVar(
            value=int(self.cfg.get("lesson_period_grace_minutes") or 5))
        tk.Spinbox(
            grace_row, from_=0, to=30, width=5,
            textvariable=self.v_grace, justify="center",
            font=_font(9), bg=SOFT, fg=TEXT, relief="flat",
            highlightthickness=0).pack(side="left", padx=px(6))
        tk.Label(grace_row, text="分钟", bg=CARD, fg=MUTED,
                 font=_font(9)).pack(side="left")
        tk.Label(
            c_ci,
            text="每节课结束后和下一节开始前，各在设定窗口内归入对应科目；"
                 "放学后同样使用最后一节的课后窗口。科目切换时自动删除上一组"
                 "快捷方式，并为下一科重建；不会修改归档文件夹中的原文件。",
            bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
            wraplength=px(540)).pack(anchor="w", padx=px(14),
                                      pady=(0, px(6)))
        cirow = tk.Frame(c_ci, bg=CARD)
        cirow.pack(fill="x", padx=px(14), pady=(0, px(12)))
        self.lbl_ci = tk.Label(cirow, text="", bg=CARD, fg=TEXT, font=_font(9),
                               anchor="w", justify="left")
        self.lbl_ci.pack(side="left", fill="x", expand=True)
        FlatButton(cirow, "刷新状态", self._refresh_ci_label).pack(side="right")
        self._refresh_ci_label()

        # ---- AI 功能
        c_ai = self._card(wrap, "AI 功能")
        ask_threshold, auto_threshold = config.ai_confidence_thresholds(
            self.cfg)
        file_ask_threshold = config.ai_file_confidence_threshold(self.cfg)
        self.v_ai_enabled = self._var("ai_enabled")
        self._check(c_ai, "启用 AI 功能", self.v_ai_enabled)
        self._setting_entry(c_ai, "接口 URL", "v_ai_url", "ai_url")
        self._setting_entry(c_ai, "模型名称", "v_ai_model", "ai_model")
        self._setting_entry(
            c_ai, "API 密钥", "v_ai_key", "ai_api_key", secret=True)
        tk.Label(
            c_ai,
            text="使用 OpenAI 兼容的 API 格式，也兼容以 /responses 结尾的 Responses API",
            bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
            wraplength=px(540)).pack(anchor="w", padx=px(14),
                                      pady=(0, px(12)))
        self.v_ai_use_suggestions = self._var("ai_use_suggestions")
        self._check(
            c_ai, "使用 AI 建议（非上课时所有归档文件均等待 AI 判断）",
            self.v_ai_use_suggestions)
        tk.Label(
            c_ai,
            text="移到建议优先级为：文件名关键字 > AI 建议 > 历史归档相似记录",
            bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
            wraplength=px(540)).pack(anchor="w", padx=px(14),
                                      pady=(0, px(12)))
        self.v_ai_auto_non_lesson = self._var("ai_auto_move_non_lesson")
        self._check(
            c_ai, "非上课时 AI 自动归档（高把握度建议直接移入科目文件夹）",
            self.v_ai_auto_non_lesson)
        auto_row = tk.Frame(c_ai, bg=CARD)
        auto_row.pack(fill="x", padx=px(14), pady=(px(2), px(5)))
        tk.Label(auto_row, text="非上课时 AI 把握程度超过", bg=CARD, fg=TEXT,
                 font=_font(9)).pack(side="left")
        self.v_ai_auto_move_threshold = tk.IntVar(value=auto_threshold)
        tk.Spinbox(
            auto_row, from_=0, to=100, width=5,
            textvariable=self.v_ai_auto_move_threshold, justify="center",
            font=_font(9), bg=SOFT, fg=TEXT, relief="flat",
            highlightthickness=0).pack(side="left", padx=px(6))
        tk.Label(auto_row, text="% 时，自动归档到 AI 建议科目", bg=CARD,
                 fg=MUTED, font=_font(9)).pack(side="left")
        self.v_lesson_ai_verify = self._var("lesson_ai_verify")
        self._check(
            c_ai, "上课时使用 AI 校验当前科目",
            self.v_lesson_ai_verify)
        ask_row = tk.Frame(c_ai, bg=CARD)
        ask_row.pack(fill="x", padx=px(14), pady=(px(2), px(3)))
        tk.Label(ask_row, text="上课时 AI 把握程度超过", bg=CARD, fg=TEXT,
                 font=_font(9)).pack(side="left")
        self.v_ai_ask_threshold = tk.IntVar(value=ask_threshold)
        tk.Spinbox(
            ask_row, from_=0, to=100, width=5,
            textvariable=self.v_ai_ask_threshold, justify="center",
            font=_font(9), bg=SOFT, fg=TEXT, relief="flat",
            highlightthickness=0).pack(side="left", padx=px(6))
        tk.Label(ask_row, text="% 时，询问当前科目", bg=CARD, fg=MUTED,
                 font=_font(9)).pack(side="left")
        tk.Label(
            c_ai,
            text="AI科目校验功能即每节课第一次自动移动文件后，请求AI根据文件名判断当前科目，"
                 "并弹窗询问最终科目（适用于调课的情况）",
            bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
            wraplength=px(540)).pack(anchor="w", padx=px(14),
                                      pady=(0, px(12)))
        self.v_lesson_ai_verify_each_file = self._var(
            "lesson_ai_verify_each_file")
        self._check(
            c_ai, "上课时对每个文件使用AI校验并单独移动",
            self.v_lesson_ai_verify_each_file)
        file_ask_row = tk.Frame(c_ai, bg=CARD)
        file_ask_row.pack(
            fill="x", padx=px(14), pady=(px(2), px(3)))
        tk.Label(
            file_ask_row, text="单文件 AI 把握程度超过", bg=CARD, fg=TEXT,
            font=_font(9)).pack(side="left")
        self.v_ai_file_ask_threshold = tk.IntVar(
            value=file_ask_threshold)
        tk.Spinbox(
            file_ask_row, from_=0, to=100, width=5,
            textvariable=self.v_ai_file_ask_threshold, justify="center",
            font=_font(9), bg=SOFT, fg=TEXT, relief="flat",
            highlightthickness=0).pack(side="left", padx=px(6))
        tk.Label(
            file_ask_row, text="% 时，全屏询问该文件的科目", bg=CARD,
            fg=MUTED, font=_font(9)).pack(side="left")
        tk.Label(
            c_ai,
            text="开启后，每个按当前课程自动移动的文件完成后都会单独请求 AI "
                 "校验；把握程度超过上方独立阈值且判断为其他科目时，会全屏询问"
                 "并只移动该文件；选择“都不是”会取消移动并放回桌面。"
                 "不改变课表或其他文件。同时开启“校验当前科目”"
                 "时先校验当前科目，已经校验过科目的文件不再重复单文件校验。",
            bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
            wraplength=px(540)).pack(anchor="w", padx=px(14),
                                      pady=(0, px(12)))

        # ---- 关注哪些文件
        c3 = self._card(wrap, "关注哪些文件")
        tk.Label(c3, text="快捷方式（.lnk / .url）和临时文件永远不会提醒。",
                 bg=CARD, fg=MUTED, font=_font(8), anchor="w").pack(
            anchor="w", padx=px(14), pady=(0, px(4)))
        for kind, label in config.AUTO_KIND_CHOICES:
            self._check(c3, label, self.v_kinds[kind])
        self._check(c3, "认不出科目时，弹窗提示选择目标文件夹",
                    self.v_ask)
        tk.Frame(c3, bg=CARD, height=px(6)).pack()

        c4 = self._card(wrap, "提示人物")
        self.char_card = c4
        box = tk.Frame(c4, bg=CARD)
        box.pack(fill="x", padx=px(14), pady=(px(2), px(8)))
        self.char_box = box
        self.char_disabled_note = tk.Label(
            c4, text="已使用简洁中性通知，人物立绘和对话尾巴不会显示。",
            bg=CARD, fg=MUTED, font=_font(9), anchor="w")
        imgs = self._load_char_thumbs()
        for cid, name, path in paths.builtin_characters():
            cell = tk.Frame(box, bg=CARD)
            cell.pack(side="left", padx=(0, px(10)))
            img = imgs.get(cid)
            if img is not None:
                lbl = tk.Label(cell, image=img, bg=CARD, cursor="hand2",
                               highlightthickness=2, highlightbackground=BORDER)
                lbl.image = img
            else:
                lbl = tk.Label(cell, text="(无预览)", bg=CARD, fg=MUTED,
                               font=_font(8), width=10, height=5)
            lbl.pack()
            radio = tk.Radiobutton(
                cell, text=name, value=cid, variable=self.v_character,
                bg=CARD, fg=TEXT, font=_font(9), activebackground=CARD,
                selectcolor="#FFFFFF", highlightthickness=0,
                cursor="hand2")
            radio.pack()
            lbl.bind("<Button-1>", lambda e, c=cid:
                     self._select_character(c))
        self.char_preview_button = FlatButton(
            c4, "预览气泡效果", self._preview, "ghost")
        self.char_preview_button.pack(
            anchor="w", padx=px(14), pady=(0, px(10)))

        c5 = self._card(wrap, "科目文件夹（名称与实际路径可分别设置）")
        self.subjects_card = c5
        self._check(c5, "禁止自动添加科目文件夹",
                    self.v_prevent_auto_create)
        tk.Label(
            c5,
            text="勾选后，自动文件移动仅在目标文件夹已经存在时执行；"
                 "文件夹不存在时保持文件原位，也不显示提醒。",
            bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
            wraplength=px(540)).pack(anchor="w", padx=px(14),
                                      pady=(0, px(6)))
        tk.Label(
            c5,
            text="程序内名称用于识别和提醒；实际文件夹可位于任意位置。"
                 "留空时仍使用桌面下的同名文件夹。",
            bg=CARD, fg=MUTED, font=_font(8), anchor="w", justify="left",
            wraplength=px(540)).pack(anchor="w", padx=px(14),
                                      pady=(0, px(6)))
        holder = tk.Frame(c5, bg=CARD)
        holder.pack(fill="both", expand=True, padx=px(14), pady=(px(2), px(6)))
        self.lst = tk.Listbox(holder, bg=SOFT, fg=TEXT, font=_font(10),
                              relief="flat", bd=0, highlightthickness=0,
                              height=6, selectbackground="#DCE9F7",
                              selectforeground=TEXT, activestyle="none")
        sb = tk.Scrollbar(holder, command=self.lst.yview, relief="flat",
                          bd=0, width=px(12))
        self.lst.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.lst.pack(side="left", fill="both", expand=True)
        self.lst.bind("<Double-Button-1>", lambda e: self._edit_subject())

        brow = tk.Frame(c5, bg=CARD)
        brow.pack(fill="x", padx=px(14), pady=(0, px(4)))
        FlatButton(brow, "添加", self._add_subject).pack(side="left")
        FlatButton(brow, "编辑", self._edit_subject).pack(side="left", padx=px(6))
        FlatButton(brow, "删除", self._del_subject, "danger").pack(side="left")
        FlatButton(brow, "从桌面重新读取", self._import_subjects).pack(
            side="left", padx=px(6))
        pathrow = tk.Frame(c5, bg=CARD)
        pathrow.pack(fill="x", padx=px(14), pady=(0, px(12)))
        FlatButton(pathrow, "选择文件夹路径…",
                   self._pick_subject_path).pack(side="left")
        FlatButton(pathrow, "恢复桌面默认路径",
                   self._reset_subject_path).pack(side="left", padx=px(6))

        foot = tk.Frame(self.win, bg=BG)
        foot.pack(fill="x", padx=px(14), pady=(0, px(12)))
        FlatButton(foot, "保存设置", self.save, "primary").pack(side="right")
        FlatButton(foot, "取消", self.hide).pack(side="right", padx=px(8))
        FlatButton(foot, "恢复默认", self._reset).pack(side="left")

        self._reload_subjects()
        self.v_disable_personification.trace_add(
            "write", lambda *_args: self._update_personification_ui())
        self._update_personification_ui()
        self.scroll.enable_touch_scroll()

    def _card(self, parent, title):
        outer = Card(parent, title)
        outer.pack(fill="x", pady=(0, px(10)))
        return outer

    def _check(self, parent, text, var, side=None):
        cb = tk.Checkbutton(parent, text=text, variable=var, bg=CARD, fg=TEXT,
                            font=_font(10), anchor="w", activebackground=CARD,
                            selectcolor="#FFFFFF", highlightthickness=0,
                            cursor="hand2")
        if side:
            cb.pack(side=side, padx=(px(14) if side == "left" else 0, px(8)),
                    pady=(0, px(4)))
        else:
            cb.pack(anchor="w", padx=px(14), pady=px(2))
        return cb

    def _setting_entry(self, parent, label, attr, key, secret=False):
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", padx=px(14), pady=px(3))
        tk.Label(row, text=label, bg=CARD, fg=TEXT, font=_font(9),
                 width=9, anchor="w").pack(side="left")
        var = self._var(key)
        setattr(self, attr, var)
        entry = tk.Entry(
            row, textvariable=var, show="*" if secret else "",
            bg=SOFT, fg=TEXT, insertbackground=TEXT, relief="flat",
            highlightthickness=0, font=_font(9))
        entry.pack(side="left", fill="x", expand=True, ipady=px(5))
        return entry

    def _on_dur(self, _v):
        self.lbl_dur.configure(text="%d 秒" % self.v_duration.get())

    def _on_wheel(self, ev):
        self.scroll.on_wheel(ev)

    # -------------------------------------------------------- 下载文件夹
    def _downloads_display(self):
        custom = str(self.cfg.get("downloads_path") or "").strip()
        path = custom or winapi.get_downloads_path()
        if not path or not os.path.isdir(path):
            return "（没找到，请点「更改…」指定）"
        return short_path(path, 46)

    def _refresh_dl_label(self):
        self.lbl_dl.configure(text=self._downloads_display())

    def _pick_downloads(self):
        from tkinter import filedialog
        cur = (str(self.cfg.get("downloads_path") or "").strip()
               or winapi.get_downloads_path())
        chosen = filedialog.askdirectory(
            parent=self.win, title="选择下载文件夹",
            initialdir=cur if os.path.isdir(cur) else None)
        if not chosen:
            return
        self.cfg["downloads_path"] = os.path.normpath(chosen)
        self._refresh_dl_label()

    def _use_auto_downloads(self):
        self.cfg["downloads_path"] = ""
        self._refresh_dl_label()

    # ------------------------------------------------- ClassIsland 联动
    def _refresh_ci_label(self):
        try:
            preview_cfg = dict(self.cfg)
            preview_cfg["classisland_ipc"] = bool(self.v_lesson_ipc.get())
            if (preview_cfg["classisland_ipc"]
                    and not self.app.cfg.get("classisland_ipc")):
                text = "保存设置后将解压并启动 IPC helper"
            else:
                text = lesson.describe(cfg=preview_cfg,
                                       ipc=self.app.lesson_ipc)
        except Exception:
            text = "无法读取 ClassIsland 状态"
        if not self.v_lesson.get():
            text = "已关闭（开启后才会读取课程）"
        self.lbl_ci.configure(text=text)

    def _select_character(self, cid):
        if self.v_disable_personification.get():
            return
        self.v_character.set(cid)

    def _update_personification_ui(self):
        box = getattr(self, "char_box", None)
        if box is None:
            return
        if self.v_disable_personification.get():
            if self.char_card.title_label is not None:
                self.char_card.title_label.configure(text="提示样式")
            if box.winfo_manager():
                box.pack_forget()
            if not self.char_disabled_note.winfo_manager():
                self.char_disabled_note.pack(
                    anchor="w", padx=px(14), pady=(px(2), px(8)),
                    before=self.char_preview_button)
        else:
            if self.char_card.title_label is not None:
                self.char_card.title_label.configure(text="提示人物")
            if self.char_disabled_note.winfo_manager():
                self.char_disabled_note.pack_forget()
            if not box.winfo_manager():
                box.pack(fill="x", padx=px(14), pady=(px(2), px(8)),
                         before=self.char_preview_button)

    def _load_char_thumbs(self):
        out = {}
        try:
            from PIL import Image, ImageTk
        except Exception:
            return out
        for cid, _name, path in paths.builtin_characters():
            try:
                im = Image.open(path).convert("RGBA")
                im.thumbnail((px(72), px(72)), Image.LANCZOS)
                bg = Image.new("RGBA", im.size, (238, 242, 247, 255))
                bg.alpha_composite(im)
                photo = ImageTk.PhotoImage(bg.convert("RGB"))
                out[cid] = photo
                self._char_imgs.append(photo)
            except Exception:
                continue
        return out

    # ------------------------------------------------------------ 科目
    def _reload_subjects(self):
        self.lst.delete(0, "end")
        for s in self.cfg.get("subjects", []):
            folder = config.subject_path(self.cfg, s)
            exists = os.path.isdir(folder)
            self.lst.insert("end", "%s %s  →  %s" % (
                "[已有]" if exists else "[待建]",
                config.short_name(s.get("name", ""), 22),
                short_path(folder, 34)))

    def _selected(self):
        sel = self.lst.curselection()
        if not sel:
            return None, None
        return sel[0], self.cfg["subjects"][sel[0]]

    def _add_subject(self):
        name = simpledialog.askstring(
            "添加科目", "程序内显示的科目名称：", parent=self.win)
        if not name or not name.strip():
            return
        name = name.strip()
        if name in config.subject_names(self.cfg):
            messagebox.showwarning("重复", "「%s」已经存在了。" % name, parent=self.win)
            return
        kws = simpledialog.askstring(
            "关键词", "用于识别文件的关键词（用逗号分隔，可留空）：",
            parent=self.win) or ""
        entry = config.normalize_subject(name)
        for k in kws.replace("，", ",").split(","):
            k = k.strip()
            if k and k not in entry["keywords"]:
                entry["keywords"].append(k)
        self.cfg["subjects"].append(entry)
        self._reload_subjects()
        idx = len(self.cfg["subjects"]) - 1
        self.lst.selection_set(idx)
        self.lst.see(idx)

    def _edit_subject(self):
        idx, entry = self._selected()
        if entry is None:
            messagebox.showinfo("提示", "请先在列表里选择一个科目。", parent=self.win)
            return
        name = simpledialog.askstring("编辑科目", "程序内显示的科目名称：",
                                      initialvalue=entry.get("name", ""),
                                      parent=self.win)
        if name is None:
            return
        name = name.strip()
        if not name:
            return
        if any(i != idx and s.get("name") == name
               for i, s in enumerate(self.cfg.get("subjects", []))):
            messagebox.showwarning("重复", "「%s」已经存在了。" % name,
                                   parent=self.win)
            return
        kws = simpledialog.askstring(
            "关键词", "关键词（用逗号分隔）：",
            initialvalue=",".join(entry.get("keywords", [])), parent=self.win)
        if kws is None:
            return
        new = config.normalize_subject({
            "name": name,
            "path": entry.get("path", ""),
        })
        for k in kws.replace("，", ",").split(","):
            k = k.strip()
            if k and k not in new["keywords"]:
                new["keywords"].append(k)
        self.cfg["subjects"][idx] = new
        self._reload_subjects()

    def _del_subject(self):
        idx, entry = self._selected()
        if entry is None:
            messagebox.showinfo("提示", "请先在列表里选择一个科目。", parent=self.win)
            return
        if messagebox.askyesno("删除", "确定不再监控「%s」吗？（不会删除文件夹）"
                               % entry.get("name", ""), parent=self.win):
            self.cfg["subjects"].pop(idx)
            self._reload_subjects()

    def _import_subjects(self):
        desktop = self.cfg.get("desktop_path") or winapi.get_desktop_path()
        try:
            found = [e for e in sorted(os.listdir(desktop))
                     if os.path.isdir(os.path.join(desktop, e))
                     and not e.startswith(".") and not e.startswith("$")]
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("失败", "读取桌面失败：%s" % e, parent=self.win)
            return
        have = set(config.subject_names(self.cfg))
        added = 0
        for name in found:
            if name in have:
                continue
            self.cfg["subjects"].append(config.normalize_subject(name))
            added += 1
        self._reload_subjects()
        messagebox.showinfo("完成", "从桌面新增了 %d 个科目文件夹。" % added,
                            parent=self.win)

    def _pick_subject_path(self):
        from tkinter import filedialog
        idx, entry = self._selected()
        if entry is None:
            messagebox.showinfo("提示", "请先在列表里选择一个科目。",
                                parent=self.win)
            return
        current = config.subject_path(self.cfg, entry)
        chosen = filedialog.askdirectory(
            parent=self.win,
            title="选择「%s」的实际文件夹" % entry.get("name", ""),
            initialdir=current if os.path.isdir(current) else None)
        if not chosen:
            return
        self.cfg["subjects"][idx]["path"] = os.path.normpath(chosen)
        self._reload_subjects()
        self.lst.selection_set(idx)
        self.lst.see(idx)

    def _reset_subject_path(self):
        idx, entry = self._selected()
        if entry is None:
            messagebox.showinfo("提示", "请先在列表里选择一个科目。",
                                parent=self.win)
            return
        self.cfg["subjects"][idx]["path"] = ""
        self._reload_subjects()
        self.lst.selection_set(idx)
        self.lst.see(idx)

    # ------------------------------------------------------------ 动作
    def _preview(self):
        cid = self.v_character.get()
        subject = "数学"
        exists = config.subject_exists(self.cfg, subject)
        move_text = (("移动到「%s」" % subject) if exists
                     else ("新建「%s」并移入" % subject))
        buttons = []
        if self.v_move.get():
            buttons.append(
                {"id": "move", "text": move_text, "kind": "primary"})
        if self.v_open.get():
            buttons.append(
                {"id": "other", "text": "放置在其他文件夹", "kind": "ghost"})
        buttons.append(
            {"id": "dismiss", "text": "稍后处理", "kind": "ghost"})
        closable = True
        if self.v_force.get():
            buttons = [b for b in buttons if b["id"] != "dismiss"]
            if not buttons:
                buttons = [{"id": "other", "text": "放置在其他文件夹",
                            "kind": "primary"}]
            closable = False
        spec = {
            "title": "老师好呀，发现一个新文件",
            "body": ["《第三单元数学测试卷.docx》",
                     "大小 128.5 KB · 来自 U 盘 E:\\", ""],
            "hint": "建议归档到「数学」文件夹 · 文件名包含「数学」",
            "buttons": buttons,
            "closable": closable,
            "accent": "#2F855A",
        }
        old = (self.app.cfg.get("character"), self.app.cfg.get("corner"),
               self.app.cfg.get("disable_personification"),
               self.app.cfg.get("hide_dialog_close_button"))
        self.app.cfg["character"] = cid
        self.app.cfg["corner"] = self.v_corner.get()
        self.app.cfg["disable_personification"] = bool(
            self.v_disable_personification.get())
        self.app.cfg["hide_dialog_close_button"] = bool(
            self.v_hide_dialog_close.get())
        # Preview uses a finite lifetime even in force mode so it cannot trap
        # the settings window while the user is experimenting.
        self.app._show(spec, duration=max(8, int(self.v_duration.get())))
        self.app.cfg["character"] = old[0]
        self.app.cfg["corner"] = old[1]
        self.app.cfg["disable_personification"] = old[2]
        self.app.cfg["hide_dialog_close_button"] = old[3]

    def _reset(self):
        if not messagebox.askyesno("恢复默认", "确定把所有设置恢复为默认值吗？",
                                   parent=self.win):
            return
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.cfg["subjects"] = config.build_default_subjects(
            self.cfg.get("desktop_path") or winapi.get_desktop_path())
        self.v_autostart.set(False)
        self.v_start_min.set(True)
        self.v_close_tray.set(True)
        self.v_sound.set(True)
        self.v_move.set(True)
        self.v_open.set(True)
        self.v_character.set("teacher_f")
        self.v_corner.set("br")
        self.v_mode.set("smart")
        self.v_duration.set(14)
        self.v_paused.set(False)
        self.v_ask.set(True)
        self.v_hide_before_delete.set(False)
        self.v_force.set(False)
        self.v_hide_dialog_close.set(False)
        self.v_prevent_auto_create.set(False)
        self.v_disable_personification.set(False)
        self.v_downloads.set(False)
        self.cfg["downloads_path"] = ""
        self.v_lesson.set(False)
        self.v_lesson_auto.set(False)
        self.v_lesson_ipc.set(False)
        self.v_lesson_shortcuts.set(False)
        self.v_shortcut_count.set(5)
        self.v_lesson_sort.set(False)
        self.v_auto_extra.set(False)
        self.v_symlink.set(False)
        self.v_grace.set(5)
        self.v_ai_enabled.set(False)
        self.v_ai_url.set("")
        self.v_ai_model.set("")
        self.v_ai_key.set("")
        self.v_ai_use_suggestions.set(True)
        self.v_ai_auto_non_lesson.set(False)
        self.v_lesson_ai_verify.set(False)
        self.v_lesson_ai_verify_each_file.set(False)
        self.v_ai_ask_threshold.set(75)
        self.v_ai_file_ask_threshold.set(75)
        self.v_ai_auto_move_threshold.set(95)
        self._refresh_ci_label()
        self._refresh_dl_label()
        for k, _l in config.AUTO_KIND_CHOICES:
            self.v_kinds[k].set(k in config.DEFAULTS["auto_kinds"])
        self._reload_subjects()
        self._update_personification_ui()

    def save(self):
        ai_url = str(self.v_ai_url.get() or "").strip()
        ai_model = str(self.v_ai_model.get() or "").strip()
        try:
            ask_threshold = int(self.v_ai_ask_threshold.get())
            file_ask_threshold = int(self.v_ai_file_ask_threshold.get())
            auto_threshold = int(self.v_ai_auto_move_threshold.get())
        except (TypeError, ValueError, tk.TclError):
            messagebox.showerror(
                "AI 阈值无效", "AI 把握程度阈值必须是 0～100 的整数。",
                parent=self.win)
            return
        if (not 0 <= ask_threshold <= 100
                or not 0 <= file_ask_threshold <= 100
                or not 0 <= auto_threshold <= 100):
            messagebox.showerror(
                "AI 阈值无效",
                "所有 AI 把握程度阈值都必须在 0～100 之间。",
                parent=self.win)
            return
        if self.v_ai_enabled.get():
            if not ai_url or not ai_model:
                messagebox.showerror(
                    "AI 设置不完整", "启用 AI 时必须填写接口 URL 和模型名称。",
                    parent=self.win)
                return
            if not ai_url.lower().startswith(("http://", "https://")):
                messagebox.showerror(
                    "AI 地址无效", "接口 URL 必须以 http:// 或 https:// 开头。",
                    parent=self.win)
                return
        if (self.v_ai_auto_non_lesson.get()
                and not (self.v_ai_enabled.get()
                         and self.v_ai_use_suggestions.get())):
            messagebox.showerror(
                "AI 自动归档设置不完整",
                "非上课时 AI 自动归档需要同时开启 AI 功能和使用 AI 建议。",
                parent=self.win)
            return
        if self.v_lesson_ai_verify.get() and not (
                self.v_ai_enabled.get()
                and self.v_lesson.get()
                and self.v_lesson_auto.get()):
            messagebox.showerror(
                "AI 课程校验设置不完整",
                "使用 AI 校验当前科目需要同时开启 AI、ClassIsland 科目建议"
                "和上课时直接归档。",
                parent=self.win)
            return
        if self.v_lesson_ai_verify_each_file.get() and not (
                self.v_ai_enabled.get()
                and self.v_lesson.get()
                and self.v_lesson_auto.get()):
            messagebox.showerror(
                "AI 单文件校验设置不完整",
                "上课时对每个文件使用 AI 校验并单独移动需要同时开启 AI、"
                "ClassIsland 科目建议和上课时直接归档。",
                parent=self.win)
            return
        wants_symlink = bool(self.v_symlink.get())
        previous_symlink = bool(self.app.cfg.get("lesson_use_symlinks"))
        restart_required = wants_symlink and not winapi.is_admin()
        task_sync = (wants_symlink and (
            not previous_symlink
            or bool(self.v_autostart.get())
            != bool(self.app.cfg.get("autostart"))
            or not winapi.scheduled_task_exists()))
        if task_sync:
            ok, err = self.app.configure_symlink_task(
                True, bool(self.v_autostart.get()))
            if not ok:
                messagebox.showerror(
                    "无法配置管理员启动",
                    "任务计划程序配置失败：%s\n\n可以取消“创建软链接”后保存。"
                    % err, parent=self.win)
                return
        elif previous_symlink and not wants_symlink:
            ok, err = self.app.configure_symlink_task(False, False)
            if not ok:
                messagebox.showerror(
                    "任务计划清理失败", err, parent=self.win)
                return
        cfg = self.app.cfg
        cfg["autostart"] = bool(self.v_autostart.get())
        cfg["start_minimized"] = bool(self.v_start_min.get())
        cfg["close_to_tray"] = bool(self.v_close_tray.get())
        cfg["sound"] = bool(self.v_sound.get())
        cfg["show_move_button"] = bool(self.v_move.get())
        cfg["show_open_button"] = bool(self.v_open.get())
        cfg["character"] = self.v_character.get()
        cfg["corner"] = self.v_corner.get()
        cfg["detect_mode"] = self.v_mode.get()
        cfg["duration"] = int(self.v_duration.get())
        cfg["paused"] = bool(self.v_paused.get())
        cfg["ask_unknown"] = bool(self.v_ask.get())
        cfg["hide_before_delete"] = bool(self.v_hide_before_delete.get())
        cfg["force_archive"] = bool(self.v_force.get())
        cfg["hide_dialog_close_button"] = bool(
            self.v_hide_dialog_close.get())
        cfg["prevent_auto_create_subject_folders"] = bool(
            self.v_prevent_auto_create.get())
        cfg["disable_personification"] = bool(
            self.v_disable_personification.get())
        kinds = [k for k, _l in config.AUTO_KIND_CHOICES
                 if self.v_kinds[k].get()]
        cfg["auto_kinds"] = kinds
        cfg["watch_downloads"] = bool(self.v_downloads.get())
        cfg["downloads_path"] = str(self.cfg.get("downloads_path") or "").strip()
        cfg["classisland_enabled"] = bool(self.v_lesson.get())
        cfg["classisland_auto"] = bool(self.v_lesson_auto.get())
        cfg["classisland_ipc"] = bool(self.v_lesson_ipc.get())
        cfg["lesson_shortcuts"] = bool(self.v_lesson_shortcuts.get())
        cfg["lesson_sort_shortcuts"] = bool(self.v_lesson_sort.get())
        cfg["lesson_auto_extra_shortcuts"] = bool(self.v_auto_extra.get())
        cfg["lesson_use_symlinks"] = wants_symlink
        try:
            shortcut_count = int(self.v_shortcut_count.get())
        except (TypeError, ValueError, tk.TclError):
            shortcut_count = 5
        cfg["lesson_shortcut_count"] = max(1, min(50, shortcut_count))
        try:
            grace_minutes = int(self.v_grace.get())
        except (TypeError, ValueError, tk.TclError):
            grace_minutes = 5
        cfg["lesson_period_grace_minutes"] = max(0, min(30, grace_minutes))
        cfg["ai_enabled"] = bool(self.v_ai_enabled.get())
        cfg["ai_url"] = ai_url
        cfg["ai_model"] = ai_model
        cfg["ai_api_key"] = str(self.v_ai_key.get() or "").strip()
        cfg["ai_use_suggestions"] = bool(
            self.v_ai_use_suggestions.get())
        cfg["ai_auto_move_non_lesson"] = bool(
            self.v_ai_auto_non_lesson.get())
        cfg["lesson_ai_verify"] = bool(self.v_lesson_ai_verify.get())
        cfg["lesson_ai_verify_each_file"] = bool(
            self.v_lesson_ai_verify_each_file.get())
        cfg["lesson_ai_ask_threshold"] = ask_threshold
        cfg["lesson_ai_file_ask_threshold"] = file_ask_threshold
        cfg["lesson_ai_auto_move_threshold"] = auto_threshold
        cfg["subjects"] = self.cfg.get("subjects", [])
        cfg["first_run"] = False
        ok, err = config.save(cfg)
        if not ok:
            messagebox.showerror("保存失败", err, parent=self.win)
            return
        self.app.apply_config(cfg)
        if restart_required:
            if not self.app.restart_with_elevated_task():
                messagebox.showwarning(
                    "需要手动重启",
                    "任务计划已配置，但自动重启失败。请退出软件后从任务计划"
                    "程序运行“classDesktopManager-Elevated”。",
                    parent=self.win)
        self.app._show({
            "title": "设置已保存",
            "body": ["开机自启动：%s" % ("已开启" if cfg["autostart"] else "已关闭"),
                     "下载文件夹监视：%s" % ("已开启" if cfg["watch_downloads"] else "已关闭"),
                     ("提示方式：无人物中性提示"
                      if cfg["disable_personification"] else
                      "提示人物：%s" % paths.CHARACTER_NAMES.get(
                          cfg["character"], cfg["character"]))],
            "hint": "随时可以在托盘菜单里重新打开设置",
            "buttons": [{"id": "dismiss", "text": "好的", "kind": "primary"}],
            "accent": "#2B6CB0",
        }, duration=6)
        self.hide()
