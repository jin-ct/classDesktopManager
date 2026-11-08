# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Native smoke test for the centered overlay and checkbox hit target."""
from __future__ import annotations

import os
import sys
import time
import ctypes
from ctypes import wintypes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from dsr import bubble, uithread, winapi  # noqa: E402


def main():
    winapi.set_dpi_awareness()
    fired = []
    ui = uithread.UiThread(
        setup=lambda _ui: bubble.BubbleManager(scale=winapi.dpi_scale()))
    ui.start()
    if not ui.ready.wait(6):
        print("FAIL UiThread")
        return 1
    manager = ui.obj
    spec = {
        "title": "归档完成",
        "body": ["文件已移入桌面上对应科目文件夹，但您仍然可在「数学」"
                 "课时通过桌面快捷方式打开"],
        "hint": "文件：测试.pdf",
        "checkbox": {
            "id": "compact",
            "text": "下次仅在右下角提醒",
            "checked": True,
        },
        "buttons": [
            {"id": "cancel_archive", "text": "取消归档", "kind": "ghost"},
            {"id": "dismiss", "text": "完成", "kind": "primary"},
        ],
        "show_character": False,
    }
    win = ui.call(
        lambda: manager.show(
            spec, duration=20, centered=True, overlay=True,
            on_action=lambda action, _win: fired.append(action)),
        timeout=10)
    time.sleep(0.5)
    ok = True
    user32 = ctypes.windll.user32
    user32.WindowFromPoint.argtypes = [winapi.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    hit = user32.WindowFromPoint(winapi.POINT(
        win.x + win.width // 2, win.y + win.height // 2))
    if hit == win.hwnd:
        print("PASS bubble above overlay")
    else:
        print("FAIL bubble above overlay", hit, win.hwnd)
        ok = False
    if not win.overlay or not win.overlay.hwnd:
        print("FAIL overlay hwnd")
        ok = False
    else:
        overlay_left, overlay_top, _right, _bottom = winapi.monitor_work_area()
        hit_outside = user32.WindowFromPoint(winapi.POINT(
            overlay_left + 8, overlay_top + 8))
        if hit_outside != win.overlay.hwnd:
            print("PASS overlay click-through")
        else:
            print("FAIL overlay click-through", hit_outside)
            ok = False
        alpha = ctypes.c_ubyte()
        flags = wintypes.DWORD()
        user32.GetLayeredWindowAttributes.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(ctypes.c_ubyte), ctypes.POINTER(wintypes.DWORD)]
        user32.GetLayeredWindowAttributes.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        visible = bool(user32.IsWindowVisible(win.overlay.hwnd))
        layered = user32.GetLayeredWindowAttributes(
            win.overlay.hwnd, None, ctypes.byref(alpha),
            ctypes.byref(flags))
        print("overlay visible=%s layered=%s alpha=%d flags=%d"
              % (visible, bool(layered), alpha.value, flags.value))
        if visible and layered and alpha.value == 112 and flags.value == 2:
            print("PASS overlay window configured")
        else:
            print("FAIL overlay window configured")
            ok = False
    rect = win.layout.checkbox_rect
    crop = win._last_img.crop(rect)
    raw = crop.tobytes()
    accent = win.layout.accent[:3]
    if sum(1 for index in range(0, len(raw), 4)
           if tuple(raw[index:index + 3]) == accent) >= 20:
        print("PASS native checkbox painted")
    else:
        print("FAIL native checkbox painted")
        ok = False
    cx = int((rect[0] + rect[2]) / 2)
    cy = int((rect[1] + rect[3]) / 2)
    lp = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
    user32.SendMessageW(win.hwnd, winapi.WM_MOUSEMOVE, 0, lp)
    user32.SendMessageW(win.hwnd, winapi.WM_LBUTTONDOWN, 1, lp)
    user32.SendMessageW(win.hwnd, winapi.WM_LBUTTONUP, 0, lp)
    time.sleep(0.2)
    if not win.spec["checkbox"]["checked"]:
        print("PASS checkbox toggled")
    else:
        print("FAIL checkbox toggled")
        ok = False
    if fired == ["checkbox"]:
        print("PASS checkbox action")
    else:
        print("FAIL checkbox action", fired)
        ok = False
    ui.call(lambda: manager.close_all(), timeout=5)
    time.sleep(0.2)
    if win.overlay is None:
        print("PASS overlay removed")
    else:
        print("FAIL overlay removed")
        ok = False
    reset_win = ui.call(lambda: manager.show({
        "title": "桌面已重置",
        "body": ["当前科目：数学"],
        "buttons": [{"id": "dismiss", "text": "知道了",
                     "kind": "primary"}],
        "closable": True,
    }, corner="br", duration=5, topmost=False), timeout=10)
    style = winapi.user32.GetWindowLongPtrW(reset_win.hwnd,
                                             winapi.GWL_EXSTYLE)
    if not (style & winapi.WS_EX_TOPMOST) and reset_win.layout.closable:
        print("PASS desktop reset bubble non-topmost and closable")
    else:
        print("FAIL desktop reset bubble non-topmost and closable")
        ok = False
    ui.call(lambda: manager.close_all(), timeout=5)
    ui.stop()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
