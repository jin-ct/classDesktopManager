# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""主界面。"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import messagebox

from . import config, paths, winapi
from .uishared import (ACCENT, BG, CARD, MUTED, OK, SOFT, TEXT,
                       ScrollFrame, center, font as _font, px, short_path)
from .ui_widgets import Card, FlatButton, PageHeader

_WORK = winapi.work_area()
WIDTH = min(px(560), int(_WORK[2] * 0.92))
HEIGHT = min(px(680), int((_WORK[3] - _WORK[1]) * 0.92))
MIN_WIDTH = min(px(480), WIDTH)
MIN_HEIGHT = min(px(480), HEIGHT)


class MainWindow:
    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title(paths.APP_NAME)
        self.win.configure(bg=BG)
        self.win.resizable(True, True)
        self.win.minsize(MIN_WIDTH, MIN_HEIGHT)
        self.win.protocol("WM_DELETE_WINDOW", self.on_close)
        try:
            self.win.iconbitmap(paths.asset_path("app.ico"))
        except Exception:
            pass
        self._build()
        center(self.win, WIDTH, HEIGHT)
        self.win.bind("<Configure>", self._on_resize)
        self.win.bind("<MouseWheel>",
                      lambda e: self.scroll.on_wheel(e))
        self.refresh()

    # ------------------------------------------------------------ 构建
    def alive(self):
        try:
            return bool(self.win.winfo_exists())
        except Exception:
            return False

    def show(self):
        if not self.alive():
            return
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()
        self.refresh()

    def hide(self):
        try:
            self.win.withdraw()
        except Exception:
            pass

    def _build(self):
        head = PageHeader(
            self.win, "classDesktopManager",
            "把教学文件放进对应的科目文件夹", height=84, title_size=16)
        self.lbl_status = head.subtitle_label

        # ---- 底栏先占位，内容再高也不会把按钮挤出去
        foot = tk.Frame(self.win, bg=BG)
        foot.pack(side="bottom", fill="x", padx=px(14), pady=(0, px(12)))
        self.foot = foot
        tk.Label(foot, text="v%s · 单击托盘图标可打开本窗口或退出"
                 % paths.APP_VERSION, bg=BG, fg=MUTED,
                 font=_font(8)).pack(side="left")
        FlatButton(foot, "退出软件", self.app.shutdown,
                   "danger").pack(side="right")
        FlatButton(foot, "关于", self._about).pack(side="right", padx=(0, px(8)))

        scroll = ScrollFrame(self.win, bg=BG)
        scroll.pack(fill="both", expand=True, padx=px(14), pady=px(12))
        self.scroll = scroll
        wrap = scroll.body

        # ---- 状态卡
        card = Card(wrap)
        card.pack(fill="x")
        self._row(card, "监视目录", "lbl_desktop")
        self._row(card, "下载目录", "lbl_downloads")
        self._row(card, "科目文件夹", "lbl_subjects")
        self._row(card, "检测方式", "lbl_mode")
        self._row(card, "关注类型", "lbl_kinds")
        tk.Frame(card, bg=CARD, height=px(8)).pack()

        # ---- 操作按钮
        btns = tk.Frame(wrap, bg=BG)
        btns.pack(fill="x", pady=(px(12), 0))
        for i in range(4):
            btns.columnconfigure(i, weight=1, uniform="b")
        self.btn_check = FlatButton(btns, "立即检测", self._check_now, "primary")
        self.btn_check.grid(row=0, column=0, sticky="ew", padx=(0, px(4)))
        self.btn_pause = FlatButton(btns, "暂停提醒", self._toggle_pause)
        self.btn_pause.grid(row=0, column=1, sticky="ew", padx=px(4))
        self.btn_desktop = FlatButton(btns, "打开桌面", self.app.open_desktop)
        self.btn_desktop.grid(row=0, column=2, sticky="ew", padx=px(4))
        self.btn_settings = FlatButton(btns, "设置", self.app.open_settings)
        self.btn_settings.grid(row=0, column=3, sticky="ew", padx=(px(4), 0))

        # ---- 科目列表
        card2 = Card(wrap, "科目文件夹（双击可直接打开）")
        card2.pack(fill="both", expand=True, pady=(px(12), 0))
        holder = tk.Frame(card2, bg=CARD)
        holder.pack(fill="both", expand=True, padx=px(14), pady=(px(4), px(12)))
        self.list_subjects = tk.Listbox(
            holder, bg=SOFT, fg=TEXT, font=_font(10), relief="flat",
            bd=0, highlightthickness=0, activestyle="none",
            selectbackground="#DCE9F7", selectforeground=TEXT, height=5)
        sb = tk.Scrollbar(holder, command=self.list_subjects.yview,
                          relief="flat", bd=0, width=px(12))
        self.list_subjects.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.list_subjects.pack(side="left", fill="both", expand=True)
        self.list_subjects.bind("<Double-Button-1>", self._open_selected)
        self.list_subjects.bind("<Return>", self._open_selected)

        # ---- 最近记录
        card3 = Card(wrap, "最近的归档记录")
        card3.pack(fill="x", pady=(px(12), 0))
        self.txt_log = tk.Text(
            card3, bg=SOFT, fg=TEXT, font=_font(9), relief="flat",
            bd=0, highlightthickness=0, height=6, wrap="none",
            state="disabled", padx=px(8), pady=px(6))
        self.txt_log.pack(fill="both", expand=True, padx=px(14),
                          pady=(px(4), px(12)))
        self._status_labels = [
            self.lbl_desktop, self.lbl_downloads, self.lbl_subjects,
            self.lbl_mode, self.lbl_kinds,
        ]

    def _row(self, card, label, attr):
        row = tk.Frame(card, bg=CARD)
        row.pack(fill="x", padx=px(14), pady=px(3))
        tk.Label(row, text=label, bg=CARD, fg=MUTED, font=_font(9),
                 width=8, anchor="w").pack(side="left")
        lbl = tk.Label(row, text="-", bg=CARD, fg=TEXT, font=_font(9),
                       anchor="w", justify="left",
                       wraplength=WIDTH - px(150))
        lbl.pack(side="left", fill="x", expand=True)
        setattr(self, attr, lbl)

    def _on_resize(self, event):
        if event.widget is not self.win:
            return
        wrap = max(px(220), event.width - px(175))
        labels = getattr(self, "_status_labels", [])
        for lbl in labels:
            lbl.configure(wraplength=wrap)

    # ------------------------------------------------------------ 刷新
    def refresh(self):
        if not self.alive():
            return
        app = self.app
        cfg = app.cfg
        paused = bool(cfg.get("paused"))
        watch_dl = bool(cfg.get("watch_downloads"))
        remind_text = ("新文件会显示归档提示"
                       if cfg.get("disable_personification")
                       else "新文件会弹出人物提示")
        self.lbl_status.configure(
            text=("已暂停提醒 · 单击「继续提醒」恢复" if paused
                  else "正在后台监视桌面%s · %s"
                       % ("和下载文件夹" if watch_dl else "", remind_text)))
        self.lbl_desktop.configure(
            text=short_path(cfg.get("desktop_path") or "-", 34))
        if watch_dl:
            dl_path = app.downloads or app.resolve_downloads_path()
            dl_text = (short_path(dl_path, 32) if dl_path
                       else "没找到下载文件夹，请到设置里指定")
        else:
            dl_text = "未监视（可在设置里开启）"
        self.lbl_downloads.configure(
            text=dl_text,
            fg=TEXT if watch_dl else MUTED)
        names = config.subject_names(cfg)
        self._subjects = names
        self.lbl_subjects.configure(text="%d 个 · %s" % (
            len(names), "、".join(names[:6]) + ("…" if len(names) > 6 else "")))
        mode = cfg.get("detect_mode", "smart")
        self.lbl_mode.configure(text={
            "smart": "智能（U 盘来源，或关注类型的新文件）",
            "usb": "仅 U 盘来源",
            "all": "桌面新增任何文件",
            "off": "关闭提醒",
        }.get(mode, mode))
        kinds = config.auto_kinds(cfg)
        if kinds:
            text = "、".join(config.kind_label(k) for k in kinds)
            if cfg.get("ask_unknown", True):
                text += "（认不出科目时会问您放哪儿）"
        else:
            text = "未选择（只提醒能认出科目的文件）"
        self.lbl_kinds.configure(text=text)
        self.btn_pause.configure(text="继续提醒" if paused else "暂停提醒",
                                 bg=OK if paused else "#FFFFFF",
                                 fg="#FFFFFF" if paused else TEXT,
                                 activebackground="#276749" if paused else "#E8EEF6")

        self.list_subjects.delete(0, "end")
        for n in names:
            folder = config.subject_path(cfg, n)
            exists = os.path.isdir(folder)
            self.list_subjects.insert(
                "end", "  %s   %s  →  %s" % (
                    "[已有]" if exists else "[待建]",
                    config.short_name(n, 28),
                    short_path(folder, 30)))

        hist = config.load_history()[-14:]
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        if not hist:
            self.txt_log.insert("end", "还没有归档记录。\n")
        else:
            for rec in reversed(hist):
                self.txt_log.insert("end", "· %s  →  %s\n"
                                    % (config.short_name(rec.get("name", ""), 30),
                                       rec.get("subject", "")))
        self.txt_log.configure(state="disabled")

    # ------------------------------------------------------------ 交互
    def _toggle_pause(self):
        self.app.toggle_pause()

    def _check_now(self):
        self.app._spawn(self.app.check_now)

    def _open_selected(self, _evt=None):
        sel = self.list_subjects.curselection()
        if not sel:
            return
        names = getattr(self, "_subjects", [])
        name = names[sel[0]] if sel[0] < len(names) else ""
        if name:
            self.app.open_subject_folder(name)

    def _about(self):
        if self.app.cfg.get("disable_personification"):
            reminder_text = (
                "把 U 盘里的文件复制到桌面时，将以简洁通知提示归档到"
                "对应的科目文件夹，并支持一键移动。")
        else:
            reminder_text = (
                "把 U 盘里的文件复制到桌面时，将以人物对话气泡提示归档到"
                "对应的科目文件夹，并支持一键移动。")
        messagebox.showinfo(
            paths.APP_NAME,
            "版本 %s\n\n%s\n\n"
            "开启「同时监视下载文件夹」后，下载完成的文件也会这样提醒。\n\n"
            "配置文件：%s" % (paths.APP_VERSION, reminder_text,
                              paths.appdata_dir()),
            parent=self.win)

    def on_close(self):
        if self.app.cfg.get("close_to_tray", True):
            self.hide()
        else:
            self.app.shutdown()
