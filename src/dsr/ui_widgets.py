# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Shared tkinter widgets used by the main, settings and folder-picker windows."""
from __future__ import annotations

import tkinter as tk

from .uishared import (ACCENT, ACCENT_D, BORDER, CARD, DANGER, MUTED, OK,
                       TEXT, WARN, font as _font, px)


class FlatButton(tk.Button):
    """One button visual shared by every tkinter window."""

    COLORS = {
        "primary": (ACCENT, "#FFFFFF", ACCENT_D),
        "success": (OK, "#FFFFFF", "#276749"),
        "ghost": ("#FFFFFF", TEXT, "#E8EEF6"),
        "warn": (WARN, "#FFFFFF", "#96601A"),
        "danger": ("#FFFFFF", DANGER, "#FBEAEA"),
    }

    def __init__(self, master, text, command, kind="ghost", width=None, **kw):
        bg, fg, active = self.COLORS.get(kind, self.COLORS["ghost"])
        options = {
            "bg": bg,
            "fg": fg,
            "activebackground": active,
            "activeforeground": fg,
            "disabledforeground": "#9CA3AF" if kind != "ghost" else MUTED,
            "relief": "flat",
            "bd": 0,
            "highlightthickness": 1,
            "highlightbackground": BORDER if kind == "ghost" else bg,
            "highlightcolor": BORDER if kind == "ghost" else bg,
            "font": _font(10, kind != "ghost"),
            "cursor": "hand2",
            "padx": px(14),
            "pady": px(7),
        }
        options.update(kw)
        super().__init__(master, text=text, command=command, **options)
        if width:
            self.configure(width=width)


class Card(tk.Frame):
    """White bordered section surface, optionally with a small heading."""

    def __init__(self, master, title=None, **kw):
        super().__init__(master, bg=CARD, highlightthickness=1,
                         highlightbackground=BORDER, **kw)
        self.title_label = None
        if title:
            self.title_label = tk.Label(
                self, text=title, bg=CARD, fg=MUTED, font=_font(9, True))
            self.title_label.pack(anchor="w", padx=px(14),
                                  pady=(px(10), px(4)))


class PageHeader(tk.Frame):
    """Colored window heading shared by all tkinter windows."""

    def __init__(self, master, title, subtitle, color=ACCENT,
                 subtitle_color="#D6E4F5", title_size=15, height=72):
        super().__init__(master, bg=color, height=px(height))
        self.pack(fill="x")
        self.pack_propagate(False)
        tk.Label(self, text=title, bg=color, fg="#FFFFFF",
                 font=_font(title_size, True)).pack(
            anchor="w", padx=px(18), pady=(px(10), 0))
        self.subtitle_label = tk.Label(
            self, text=subtitle, bg=color, fg=subtitle_color,
            font=_font(9), anchor="w")
        self.subtitle_label.pack(anchor="w", padx=px(18))
