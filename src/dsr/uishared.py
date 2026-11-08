# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""界面公共部分：DPI 缩放、窗口居中、配色、小控件。"""
from __future__ import annotations

import tkinter as tk

from . import winapi

# 进程已声明为 DPI 感知，Tk 的字号（点）会按真实 DPI 放大；
# 这里把界面里的"像素"数值统一乘上同一个系数，保证比例一致。
S = float(winapi.dpi_scale() or 1.0)
if S < 1.0:
    S = 1.0


def px(v):
    """把设计稿像素换算成当前 DPI 下的实际像素。"""
    return int(round(float(v) * S))


def center(win, w, h, bias=3):
    win.update_idletasks()
    sw = win.winfo_screenwidth()
    sh = win.winfo_screenheight()
    x = max(0, (sw - w) // 2)
    y = max(0, (sh - h) // bias)
    win.geometry("%dx%d+%d+%d" % (w, h, x, y))


BG = "#EEF2F7"
CARD = "#FFFFFF"
SOFT = "#F8FAFC"
BORDER = "#DCE3EC"
TEXT = "#1F2937"
MUTED = "#6B7280"
ACCENT = "#2B6CB0"
ACCENT_D = "#22518A"
OK = "#2F855A"
WARN = "#B7791F"
DANGER = "#C53030"
FONT = "Microsoft YaHei UI"


def font(size, bold=False):
    return (FONT, size, "bold") if bold else (FONT, size)


def short_path(path, keep=34):
    """路径太长时中间省略，避免撑破界面。"""
    if not path or len(path) <= keep:
        return path or "-"
    head = path[:max(6, keep // 2 - 2)]
    tail = path[-(keep - len(head) - 3):]
    return "%s...%s" % (head, tail)


class ScrollFrame(tk.Frame):
    """可竖向滚动的容器：把内容放进 ``.body``。"""

    # Windows 会把触摸滑动补发成按下、拖动、抬起这组鼠标消息。给滚动
    # 区域内的控件加一个独立 bindtag，让手势在控件类绑定之前被识别。
    _TOUCH_DRAG_SLOP = 7

    def __init__(self, master, bg=BG, **kw):
        super().__init__(master, bg=bg, **kw)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.vsb = tk.Scrollbar(self, orient="vertical",
                                command=self.canvas.yview, relief="flat",
                                bd=0, width=px(12))
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=bg)
        self._wid = self.canvas.create_window((0, 0), window=self.body,
                                              anchor="nw")
        self._canvas_h = 0
        self._touch_drag_tag = None
        self._touch_drag = None
        self.body.bind("<Configure>", self._on_body)
        self.canvas.bind("<Configure>", self._on_canvas)

    def _on_body(self, _e=None):
        self._resize_body()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, ev):
        self._canvas_h = ev.height
        self._resize_body(width=ev.width)

    def _resize_body(self, width=None):
        """Stretch short content to the viewport while preserving scrolling."""
        width = self.canvas.winfo_width() if width is None else width
        if width <= 1 or self._canvas_h <= 1:
            return
        height = max(self._canvas_h, self.body.winfo_reqheight())
        self.canvas.itemconfigure(self._wid, width=width, height=height)

    def on_wheel(self, ev):
        try:
            first, last = self.canvas.yview()
            if first <= 0.0 and last >= 1.0:
                return
            steps = int(-ev.delta / 120)
            if not steps:
                steps = -1 if ev.delta > 0 else 1
            self.canvas.yview_scroll(steps, "units")
        except Exception:
            pass

    def enable_touch_scroll(self, root=None):
        """让触摸屏的手指拖动也能滚动，覆盖卡片里的文字和留白。

        Tk 在 Windows 上不会把触摸拖动转换成 ``<MouseWheel>``，只会补发
        鼠标的按下/移动/抬起消息。这里在所有子控件前插入一个 bindtag，
        在确认是竖向拖动后消费后续消息；短按和水平手势不受影响。
        """
        root = self if root is None else root
        if self._touch_drag_tag is None:
            self._touch_drag_tag = "DsrTouchScroll%d" % id(self)
            tag = self._touch_drag_tag
            self.bind_class(tag, "<ButtonPress-1>", self._on_touch_press)
            self.bind_class(tag, "<B1-Motion>", self._on_touch_move)
            self.bind_class(tag, "<ButtonRelease-1>", self._on_touch_release)

        tag = self._touch_drag_tag
        pending = [root]
        while pending:
            widget = pending.pop()
            try:
                # 原生滚动条继续使用自己的拖动逻辑。
                if not isinstance(widget, tk.Scrollbar):
                    tags = widget.bindtags()
                    if tag not in tags:
                        widget.bindtags((tags[0], tag) + tuple(tags[1:]))
                pending.extend(widget.winfo_children())
            except tk.TclError:
                continue

    def _can_scroll(self):
        try:
            first, last = self.canvas.yview()
            return first > 0.0 or last < 1.0
        except tk.TclError:
            return False

    def _scroll_metrics(self):
        bbox = self.canvas.bbox("all")
        if not bbox:
            return 0.0, 1.0
        total = max(1.0, float(bbox[3] - bbox[1]))
        top = self.canvas.yview()[0] * total
        return top, total

    def _scroll_to(self, top, total):
        visible = max(1, self.canvas.winfo_height())
        top = max(0.0, min(float(top), max(0.0, total - visible)))
        self.canvas.yview_moveto(top / total)

    def _on_touch_press(self, ev):
        if not self._can_scroll():
            self._touch_drag = None
            return None
        self._touch_drag = {
            "x": ev.x_root,
            "y": ev.y_root,
            "dragging": False,
            "rejected": False,
        }
        return None

    def _on_touch_move(self, ev):
        drag = self._touch_drag
        if drag is None or drag["rejected"]:
            return None
        dx = ev.x_root - drag["x"]
        dy = ev.y_root - drag["y"]
        if not drag["dragging"]:
            slop = px(self._TOUCH_DRAG_SLOP)
            if abs(dx) < slop and abs(dy) < slop:
                return None
            if abs(dx) >= abs(dy):
                drag["rejected"] = True
                return None
            drag["dragging"] = True
            drag["anchor_y"] = ev.y_root
            drag["anchor_top"], drag["total"] = self._scroll_metrics()
            try:
                self.canvas.configure(cursor="fleur")
            except tk.TclError:
                pass
            return "break"

        top = drag["anchor_top"] - (ev.y_root - drag["anchor_y"])
        self._scroll_to(top, drag["total"])
        return "break"

    def _on_touch_release(self, ev):
        drag = self._touch_drag
        self._touch_drag = None
        if drag is None or not drag["dragging"]:
            return None
        try:
            self.canvas.configure(cursor="")
        except tk.TclError:
            pass
        try:
            # 按钮的类绑定在抬起时才恢复外观；取消这次点击后补一个 Leave，
            # 避免按钮看起来仍保持按下状态。
            ev.widget.event_generate("<Leave>")
        except tk.TclError:
            pass
        # 拖动后消费抬起事件，避免手指落在按钮/复选框时再触发一次命令。
        return "break"
