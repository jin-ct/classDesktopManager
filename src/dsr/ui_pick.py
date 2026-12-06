# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""「这个文件放哪儿呢？」——认不出科目时，让老师亲自选一个文件夹。"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import simpledialog

from . import config, paths, winapi
from .uishared import (BG, CARD, MUTED, SOFT, TEXT, WARN,
                       center as _center, font as _font, px, short_path)
from .ui_widgets import Card, FlatButton, PageHeader

WA = winapi.work_area()
W = min(px(580), int(WA[2] * 0.92))
H = min(px(620), int((WA[3] - WA[1]) * 0.92))


class FolderPicker:
    """选择归档目标文件夹的小窗口。

    用法：``FolderPicker(app, path, size, origin, kind, on_done)``，
    ``on_done(subject)`` 在老师确定后回调（取消时传空串）。
    """

    def __init__(self, app, path, size=0, origin="", kind="", on_done=None):
        self.app = app
        self.on_done = on_done
        self.path = path
        self.remember = None
        self._thumb = None

        self.win = tk.Toplevel(app.root)
        self.win.title("选择归档文件夹 - %s" % paths.APP_NAME)
        self.win.configure(bg=BG)
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._cancel)
        try:
            self.win.iconbitmap(paths.asset_path("app.ico"))
        except Exception:
            pass
        self._build()
        _center(self.win, W, H, bias=4)
        self.set_file(path, size, origin, kind, on_done)
        self.win.bind("<Escape>", lambda e: self._cancel())
        self.win.bind("<Return>", self._confirm_on_return)

    # ------------------------------------------------------------ 基础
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
        self.lst.focus_set()

    def hide(self):
        try:
            self.win.withdraw()
        except Exception:
            pass

    # ------------------------------------------------------------ 构建
    def _build(self):
        PageHeader(
            self.win, "这个文件放在哪儿呢？",
            "选好文件夹后将移动文件，并记住本次选择",
            color=WARN, subtitle_color="#FDF0D5", title_size=14, height=70)

        wrap = tk.Frame(self.win, bg=BG)
        wrap.pack(fill="both", expand=True, padx=px(14), pady=px(10))

        # ---- 文件信息卡
        info = Card(wrap)
        info.pack(fill="x")
        row = tk.Frame(info, bg=CARD)
        row.pack(fill="x", padx=px(14), pady=(px(10), px(4)))
        self.lbl_thumb = tk.Label(row, bg=SOFT, fg=MUTED, font=_font(8),
                                  width=10, height=5)
        self.lbl_thumb.pack(side="left", padx=(0, px(12)))
        col = tk.Frame(row, bg=CARD)
        col.pack(side="left", fill="both", expand=True)
        self.lbl_name = tk.Label(col, text="-", bg=CARD, fg=TEXT,
                                 font=_font(11, True), anchor="w",
                                 justify="left", wraplength=W - px(190))
        self.lbl_name.pack(anchor="w", fill="x")
        self.lbl_meta = tk.Label(col, text="-", bg=CARD, fg=MUTED,
                                 font=_font(9), anchor="w", justify="left",
                                 wraplength=W - px(190))
        self.lbl_meta.pack(anchor="w", fill="x", pady=(px(2), 0))
        tk.Frame(info, bg=CARD, height=px(6)).pack()

        # ---- 文件夹列表
        card = Card(wrap)
        card.pack(fill="both", expand=True, pady=(px(10), 0))
        tk.Label(card, text="放到哪个文件夹（已配置科目或桌面文件夹）",
                 bg=CARD, fg=MUTED,
                 font=_font(9, True)).pack(anchor="w", padx=px(14),
                                           pady=(px(10), px(4)))
        holder = tk.Frame(card, bg=CARD)
        holder.pack(fill="both", expand=True, padx=px(14), pady=(0, px(6)))
        self.lst = tk.Listbox(holder, bg=SOFT, fg=TEXT, font=_font(10),
                              relief="flat", bd=0, highlightthickness=0,
                              activestyle="none", exportselection=False,
                              selectbackground="#DCE9F7",
                              selectforeground=TEXT)
        sb = tk.Scrollbar(holder, command=self.lst.yview, relief="flat",
                          bd=0, width=px(12))
        self.lst.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.lst.pack(side="left", fill="both", expand=True)
        self.lst.bind("<<ListboxSelect>>", lambda e: self._on_select())
        self.lst.bind("<Double-Button-1>", lambda e: self._confirm())
        self.lst.bind("<MouseWheel>", self._on_wheel)

        brow = tk.Frame(card, bg=CARD)
        brow.pack(fill="x", padx=px(14), pady=(px(2), px(8)))
        FlatButton(brow, "新建文件夹…", self._new_folder).pack(side="left")
        FlatButton(brow, "打开桌面", self._open_desktop).pack(
            side="left", padx=px(6))
        FlatButton(brow, "刷新列表", self._reload).pack(side="left")

        # ---- 记住选择
        self.v_remember = tk.BooleanVar(value=False)
        self.chk = tk.Checkbutton(
            wrap, text="记住：以后相同类型的文件都放这里",
            variable=self.v_remember, bg=BG, fg=TEXT, font=_font(9),
            anchor="w", activebackground=BG, selectcolor="#FFFFFF",
            highlightthickness=0, cursor="hand2")
        self.chk.pack(anchor="w", pady=(px(8), 0))

        # ---- 底部
        foot = tk.Frame(self.win, bg=BG)
        foot.pack(fill="x", padx=px(14), pady=(0, px(12)))
        self.btn_confirm = FlatButton(
            foot, "移入这个文件夹", self._confirm, "success")
        self.btn_confirm.pack(side="right")
        FlatButton(foot, "取消", self._cancel).pack(side="right", padx=px(8))

        self._reload()

    # ------------------------------------------------------------ 数据
    def _candidates(self):
        """返回候选文件夹：既有科目 + 桌面上真实存在的其它子文件夹。"""
        desktop = self.app.desktop
        names = list(config.subject_names(self.app.cfg))
        try:
            for entry in sorted(os.listdir(desktop)):
                full = os.path.join(desktop, entry)
                if not os.path.isdir(full):
                    continue
                if entry.startswith(".") or entry.startswith("$"):
                    continue
                if entry not in names:
                    names.append(entry)
        except Exception:
            pass
        return names

    def _reload(self):
        self._names = self._candidates()
        self.lst.delete(0, "end")
        for n in self._names:
            folder = config.subject_path(self.app.cfg, n)
            exists = os.path.isdir(folder)
            self.lst.insert("end", "  %s   %s  →  %s" % (
                "[已有]" if exists else "[待建]",
                config.short_name(n, 32), short_path(folder, 30)))
        self.lst.selection_clear(0, "end")
        self.lst.yview_moveto(0)
        self._on_select()

    def _selected_name(self):
        sel = self.lst.curselection()
        if not sel or sel[0] >= len(getattr(self, "_names", [])):
            return ""
        return self._names[sel[0]]

    def _on_select(self):
        name = self._selected_name()
        if name:
            self.chk.configure(
                text="记住：以后「%s」类型的文件都放进「%s」"
                     % (config.file_ext(self.path) or "这种", name))
            self.chk.configure(state="normal")
            self.btn_confirm.configure(state="normal")
        else:
            self.chk.configure(state="disabled")
            self.btn_confirm.configure(state="disabled")

    def _on_wheel(self, ev):
        if not self._names:
            return
        steps = int(-ev.delta / 120)
        if not steps:
            steps = -1 if ev.delta > 0 else 1
        self.lst.yview_scroll(steps, "units")

    def _confirm_on_return(self, _event=None):
        if self._selected_name():
            self._confirm()
            return "break"
        return None

    def _new_folder(self):
        name = simpledialog.askstring("新建文件夹", "新文件夹的名称：",
                                      parent=self.win)
        if not name or not name.strip():
            return
        name = name.strip()
        try:
            os.makedirs(os.path.join(self.app.desktop, name), exist_ok=True)
        except Exception:
            pass
        # 顺手加进科目列表，下次就能自动识别了
        if name not in config.subject_names(self.app.cfg):
            self.app.cfg.setdefault("subjects", []).append(
                config.normalize_subject(name))
            config.save(self.app.cfg)
            self.app.refresh_main()
        self._reload()
        if name in getattr(self, "_names", []):
            idx = self._names.index(name)
            self.lst.selection_clear(0, "end")
            self.lst.selection_set(idx)
            self.lst.see(idx)
            self._on_select()

    def _open_desktop(self):
        self.app.open_desktop()

    # ------------------------------------------------------------ 换文件
    def set_file(self, path, size=0, origin="", kind="", on_done=None):
        self.path = path
        self.origin = origin
        self.on_done = on_done
        name = os.path.basename(path)
        self.win.title("选择归档文件夹 - %s" % config.short_name(name, 30))
        self.lbl_name.configure(text="《%s》" % config.short_name(name, 40))
        bits = []
        if size:
            bits.append("大小 %s" % config.human_size(size))
        if origin:
            bits.append("来自 %s" % origin)
        if kind:
            bits.append(config.kind_label(kind))
        bits.append(short_path(os.path.dirname(path), 30))
        self.lbl_meta.configure(text=" · ".join(bits))
        if not getattr(self, "_names", None):
            self._reload()
        self.v_remember.set(False)
        self._load_thumb(path, kind)
        self._on_select()

    def _load_thumb(self, path, kind):
        self.lbl_thumb.configure(image="", text="(无预览)", width=10, height=5)
        self._thumb = None
        try:
            from PIL import Image, ImageTk
            if kind == "image" or config.file_kind(os.path.basename(path)) \
                    == "image":
                im = Image.open(path).convert("RGB")
                im.thumbnail((px(104), px(78)), Image.LANCZOS)
                photo = ImageTk.PhotoImage(im)
                self._thumb = photo
                self.lbl_thumb.configure(image=photo, text="", width=0,
                                         height=0)
        except Exception:
            pass

    # ------------------------------------------------------------ 收尾
    def _confirm(self):
        name = self._selected_name()
        if not name:
            return
        remember = bool(self.v_remember.get())
        path = self.path
        origin = getattr(self, "origin", "")
        self.hide()
        self.app.place_file(path, name, origin, remember_ext=remember)
        cb = self.on_done
        self.on_done = None
        if cb:
            cb(name)

    def _cancel(self):
        self.hide()
        cb = self.on_done
        self.on_done = None
        if cb:
            cb("")
