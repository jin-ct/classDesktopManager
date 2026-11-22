# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""应用控制器：把监视、识别、气泡提醒、托盘和 tkinter 界面串起来。

线程约定
--------
* 主线程            —— tkinter（Tk 只能住在主线程）
* ``UiThread``      —— Win32 消息线程，托盘图标与气泡窗口都归它
* ``DesktopWatcher``—— 轮询桌面目录
* 若干 worker       —— 文件移动、U 盘扫描等耗时操作
"""
from __future__ import annotations

import os
import queue
import threading
import time
import traceback

from . import ai_suggest, config, fileops, lesson, paths, usbscan, winapi
from .bubble import BubbleManager
from .classisland_ipc import ClassIslandIpcClient
from .desktopwatch import DesktopWatcher
from .lesson_shortcuts import LessonShortcutManager
from .tray import TrayIcon
from .uithread import UiThread

CORNERS = {"br": "右下角", "bl": "左下角", "tr": "右上角", "tl": "左上角"}
HIDE_DELETE_DELAY_SECONDS = 3.0

PLAIN_COPY = {
    "老师好呀，发现一个新文件": "发现新文件",
    "老师好呀，这个文件放哪儿呢": "文件尚未分类",
    "老师，这个文件放在哪儿呢？": "请选择归档文件夹",
    "我没认出它属于哪一科，帮我选一个文件夹吧":
        "未识别文件所属科目，请选择目标文件夹",
    "把 U 盘里的文件复制到桌面，或下载新文件，我会立刻提醒您":
        "将 U 盘文件复制到桌面或下载新文件后，将显示归档提醒",
    "需要我一次性把它们放进对应科目文件夹吗":
        "可将已识别的文件放入建议的科目文件夹",
    "认不出的文件需要您帮我选一下文件夹":
        "未识别的文件需要指定目标文件夹",
    "咦，文件不见了": "文件已不存在",
    "没能移过去": "文件移动失败",
    "搞定啦！": "归档完成",
    "现在是暂停状态哦": "提醒已暂停",
    "文件夹很整洁": "未发现待归档文件",
    "老师您好，我是提醒小助手": "文件归档提醒",
    "以后您把 U 盘里的文件复制到桌面，":
        "将 U 盘中的文件复制到桌面，",
    "我就会跳出来提醒您归档到对应的科目文件夹。":
        "新文件出现时会提示归档到对应的科目文件夹。",
    "知道啦": "关闭",
    "知道了": "关闭",
    "好的": "关闭",
    "好": "关闭",
}


def plain_spec(spec):
    """Return a flat-toned copy of a bubble spec without first-person copy."""
    out = dict(spec)
    for key in ("title", "hint"):
        if key in out:
            out[key] = PLAIN_COPY.get(out[key], out[key])
    if "body" in out:
        out["body"] = [PLAIN_COPY.get(text, text)
                       for text in (out.get("body") or [])]
    if "buttons" in out:
        out["buttons"] = [dict(button, text=PLAIN_COPY.get(
            button.get("text", ""), button.get("text", "")))
                          for button in (out.get("buttons") or [])]
    out["show_character"] = False
    return out


def _log(msg):
    try:
        line = "[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
        with open(paths.log_path(), "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    try:
        print(msg)
    except Exception:
        pass


class App:
    def __init__(self, root, cfg):
        self.root = root
        self.cfg = cfg
        self.desktop = cfg.get("desktop_path") or winapi.get_desktop_path()
        cfg["desktop_path"] = self.desktop

        self.ui_thread = None
        self.tray = None
        self.bubbles = None
        self.watcher = None
        self.dl_watcher = None
        self.downloads = ""
        self._pending_unlock = []
        self._pending_unlock_lock = threading.RLock()
        self._unlock_event = threading.Event()
        self._unlock_stop = threading.Event()
        self._unlock_thread = None
        self.lesson_ipc = ClassIslandIpcClient(
            log_fn=_log, on_state_change=self._on_classisland_state)
        self.lesson_shortcuts = LessonShortcutManager(
            self.desktop, log_fn=_log,
            use_symlinks=bool(self.cfg.get("lesson_use_symlinks")))
        self.lesson_shortcuts.clear_stale()
        self._lesson_shortcut_stop = threading.Event()
        self._lesson_shortcut_refresh = threading.Event()
        self._lesson_shortcut_thread = None
        self._lesson_shortcut_subject = None
        self._lesson_shortcut_lock = threading.RLock()
        self._lesson_first_lock = threading.RLock()
        self._ai_lesson_lock = threading.RLock()
        self._ai_lesson_choices = {}
        self._ai_lesson_pending = {}
        self._ai_lesson_asking = set()

        self.main_window = None
        self.settings_window = None
        self.picker_window = None

        self._ui_q = queue.Queue()
        self._detect_q = queue.Queue()
        self._workers = []
        self._closing = False
        self._last_alert = 0.0
        self._recent = {}          # path -> 提醒时间，避免重复打扰
        self._char_rot = 0         # 多立绘形象的轮换计数

    # =============================================================== 启动
    def start(self):
        _log("启动：桌面目录 = %s" % self.desktop)
        self._start_ui_thread()
        self._start_watcher()
        self._sync_downloads_watcher()
        self._start_detect_worker()
        self._start_unlock_worker()
        self._start_lesson_shortcut_worker()
        self._sync_classisland_ipc()
        self._sync_autostart()
        if (self.cfg.get("lesson_use_symlinks")
                and not winapi.is_admin()):
            _log("软链接模式需要管理员权限，当前未提升")
            self.root.after(1200, lambda: self._show({
                "title": "软链接需要管理员权限",
                "body": ["当前进程没有管理员权限，课时软链接已暂停创建。"],
                "hint": "请重新保存软链接设置，通过任务计划程序重启软件",
                "buttons": [{"id": "dismiss", "text": "知道了",
                             "kind": "primary"}],
                "accent": "#B7791F",
            }, duration=10))
        self.root.after(120, self._pump_ui)

    def _sync_classisland_ipc(self):
        """Start the optional IPC helper only when explicitly enabled."""
        if self.cfg.get("classisland_ipc"):
            self.lesson_ipc.start()
        else:
            self.lesson_ipc.stop()

    def _start_ui_thread(self):
        def setup(thread):
            tray = TrayIcon(paths.asset_path("app.ico"),
                            "classDesktopManager", on_command=self._on_tray_command)
            tray.create()
            tray.set_paused(bool(self.cfg.get("paused")))
            self.tray = tray
            self.bubbles = BubbleManager(scale=winapi.dpi_scale())
            return {"tray": tray, "bubbles": self.bubbles}

        def on_error(exc):
            _log("UI 线程异常：%r" % (exc,))
            _log(traceback.format_exc())

        self.ui_thread = UiThread(setup=setup, on_error=on_error)
        self.ui_thread.start()
        self.ui_thread.ready.wait(5.0)

    def _start_watcher(self):
        self.watcher = DesktopWatcher(
            self.desktop,
            interval=float(self.cfg.get("watch_interval") or 1.0),
            on_new_file=self._on_new_file,
            on_error=lambda e: _log("监视出错：%r" % (e,)))
        self.watcher.set_paused(bool(self.cfg.get("paused")))
        self.watcher.start()

    # ------------------------------------------------------- 下载文件夹
    def downloads_enabled(self):
        return bool(self.cfg.get("watch_downloads"))

    def resolve_downloads_path(self):
        """定位下载目录。

        设置里手动指定了目录就优先用它；否则交给 Windows 已知文件夹接口，
        这样老师把下载位置改到别的盘也能找到。
        """
        custom = str(self.cfg.get("downloads_path") or "").strip()
        if custom:
            if os.path.isdir(custom):
                return custom
            _log("设置的下载目录不可用：%s" % custom)
        try:
            path = winapi.get_downloads_path()
        except Exception:
            path = ""
        if path and os.path.isdir(path):
            return path
        return ""

    def _sync_downloads_watcher(self):
        """按配置启动 / 停止 / 更新下载文件夹监视。返回实际监视的目录。"""
        if not self.downloads_enabled():
            if self.dl_watcher:
                self.dl_watcher.stop()
                self.dl_watcher = None
            self.downloads = ""
            return ""
        path = self.resolve_downloads_path()
        self.downloads = path
        if not path:
            _log("找不到下载文件夹，已跳过监视")
            if self.dl_watcher:
                self.dl_watcher.stop()
                self.dl_watcher = None
            return ""
        if self.dl_watcher and self.dl_watcher.desktop_path == path:
            self.dl_watcher.set_paused(bool(self.cfg.get("paused")))
            self.dl_watcher.set_interval(float(self.cfg.get("watch_interval") or 1.0))
            return path
        if self.dl_watcher:
            self.dl_watcher.stop()
        self.dl_watcher = DesktopWatcher(
            path,
            interval=float(self.cfg.get("watch_interval") or 1.0),
            on_new_file=lambda p, s, m: self._on_new_file(p, s, m, "下载"),
            on_error=lambda e: _log("监视下载文件夹出错：%r" % (e,)))
        self.dl_watcher.set_paused(bool(self.cfg.get("paused")))
        self.dl_watcher.start()
        _log("启动：同时监视下载文件夹 = %s" % path)
        return path

    def _start_detect_worker(self):
        t = threading.Thread(target=self._detect_loop, name="dsr-detect",
                             daemon=True)
        t.start()
        self._workers.append(t)

    def _on_classisland_state(self, _data):
        """Any lesson-state update is also a source-file unlock probe."""
        self._unlock_event.set()

    def _start_unlock_worker(self):
        if self._unlock_thread and self._unlock_thread.is_alive():
            return
        self._unlock_stop.clear()
        self._unlock_thread = threading.Thread(
            target=self._unlock_loop, name="dsr-unlock-waiter", daemon=True)
        self._unlock_thread.start()

    def _unlock_loop(self):
        while not self._unlock_stop.is_set():
            self._unlock_event.wait(3.0)
            self._unlock_event.clear()
            if self._unlock_stop.is_set():
                return
            with self._pending_unlock_lock:
                pending = list(self._pending_unlock)
            for record in pending:
                if self._unlock_stop.is_set():
                    return
                try:
                    self._retry_pending_move(record)
                except Exception:
                    _log("等待文件解锁时出错：\n%s" % traceback.format_exc())

    def _start_lesson_shortcut_worker(self):
        thread = self._lesson_shortcut_thread
        if thread and thread.is_alive():
            return
        self._lesson_shortcut_stop.clear()
        thread = threading.Thread(
            target=self._lesson_shortcut_loop,
            name="dsr-lesson-shortcuts", daemon=True)
        self._lesson_shortcut_thread = thread
        thread.start()

    def _lesson_shortcut_loop(self):
        last_subject = None
        while not self._lesson_shortcut_stop.wait(1.0):
            try:
                enabled = (not bool(self.cfg.get("paused"))
                           and bool(self.cfg.get("classisland_enabled"))
                           and bool(self.cfg.get("lesson_shortcuts"))
                           and (not self.lesson_shortcuts.use_symlinks
                                or winapi.is_admin()))
                if not enabled:
                    if last_subject is not None:
                        self.lesson_shortcuts.clear()
                        self._lesson_shortcut_subject = None
                        last_subject = None
                    continue
                info = lesson.current(cfg=self.cfg, ipc=self.lesson_ipc)
                subject = self._shortcut_subject_for_lesson(info)
                force_refresh = self._lesson_shortcut_refresh.is_set()
                self._lesson_shortcut_refresh.clear()
                subject_changed = subject != (last_subject or "")
                if not subject_changed and not force_refresh:
                    continue
                with self._lesson_shortcut_lock:
                    self._lesson_shortcut_subject = subject or None
                    last_subject = subject
                    if subject:
                        links = self.lesson_shortcuts.refresh(
                            subject,
                            self.cfg.get("lesson_shortcut_count", 5),
                            bool(self.cfg.get("lesson_sort_shortcuts")),
                            preserve_extra=bool(
                                not subject_changed
                                and self.cfg.get(
                                    "lesson_auto_extra_shortcuts")))
                        _log("课时快捷方式：%s，共 %d 个"
                             % (subject, len(links)))
                        if subject_changed:
                            self._show_desktop_reset(subject)
                    else:
                        self.lesson_shortcuts.clear()
            except Exception:
                _log("刷新课时快捷方式失败：\n%s" % traceback.format_exc())

    def _sync_autostart(self):
        """让注册表状态与配置一致。"""
        if self.cfg.get("lesson_use_symlinks"):
            cur = winapi.get_autostart_command()
            if cur:
                winapi.set_autostart(False)
            if (self.cfg.get("autostart")
                    and not winapi.scheduled_task_exists()):
                _log("软链接已启用，但管理员任务计划尚未注册")
            return
        if winapi.scheduled_task_exists():
            winapi.remove_elevated_task()
        want = bool(self.cfg.get("autostart"))
        cur = winapi.get_autostart_command()
        if want and not cur:
            ok, err = winapi.set_autostart(True)
            if not ok:
                _log("设置开机自启动失败：%s" % err)
        elif not want and cur:
            winapi.set_autostart(False)

    def configure_symlink_task(self, enabled, autostart):
        if enabled:
            return winapi.ensure_elevated_task(bool(autostart))
        return winapi.remove_elevated_task()

    def restart_with_elevated_task(self):
        if not winapi.start_elevated_task_later(2):
            return False
        self.root.after(800, self.shutdown)
        return True

    # =============================================================== 关闭
    def shutdown(self):
        if self._closing:
            return
        self._closing = True
        _log("退出")
        try:
            if self.watcher:
                self.watcher.stop()
            if self.dl_watcher:
                self.dl_watcher.stop()
            self._lesson_shortcut_stop.set()
            self._unlock_stop.set()
            self._unlock_event.set()
            self._restore_hidden_pending_sources()
            self.lesson_shortcuts.clear()
            self.lesson_ipc.stop()
        except Exception:
            pass
        try:
            if self.ui_thread and self.ui_thread.ready.is_set():
                self.ui_thread.call(lambda: self.bubbles.close_all(), 2.0)
                self.ui_thread.call(lambda: self.tray.destroy(), 2.0)
                self.ui_thread.stop(2.0)
        except Exception:
            pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass
        os._exit(0)

    # ============================================================ 线程桥
    def _ui(self, fn):
        """把 fn 丢到 tkinter 主线程执行。"""
        self._ui_q.put(fn)

    def _pump_ui(self):
        while True:
            try:
                fn = self._ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                _log(traceback.format_exc())
        if not self._closing:
            self.root.after(120, self._pump_ui)

    def _spawn(self, fn, *a, **kw):
        t = threading.Thread(target=self._guard, args=(fn, a, kw), daemon=True)
        t.start()
        return t

    def _guard(self, fn, a, kw):
        try:
            fn(*a, **kw)
        except Exception:
            _log(traceback.format_exc())

    # ============================================================ 托盘命令
    def _on_tray_command(self, cmd):
        if cmd == winapi.IDM_SHOW:
            self._ui(self.open_main)
        elif cmd == winapi.IDM_SETTINGS:
            self._ui(self.open_settings)
        elif cmd == winapi.IDM_EXIT:
            self._ui(self.shutdown)
        elif cmd == winapi.IDM_OPEN_DESKTOP:
            self.open_desktop()
        elif cmd == winapi.IDM_CHECK:
            self._spawn(self.check_now)
        elif cmd == winapi.IDM_PAUSE:
            self._ui(self.toggle_pause)

    # ============================================================ 状态切换
    def set_paused(self, paused):
        self.cfg["paused"] = bool(paused)
        config.save(self.cfg)
        if self.watcher:
            self.watcher.set_paused(paused)
        if self.dl_watcher:
            self.dl_watcher.set_paused(paused)
        if self.tray:
            self.ui_thread.post(lambda: self.tray.set_paused(paused))
        self.refresh_main()

    def toggle_pause(self):
        self.set_paused(not self.cfg.get("paused"))

    def open_desktop(self):
        try:
            os.startfile(self.desktop)          # noqa: S606
        except Exception as e:  # noqa: BLE001
            _log("打开桌面失败：%r" % (e,))

    def open_downloads(self):
        p = self.downloads or self.resolve_downloads_path()
        if not p:
            self.open_desktop()
            return
        try:
            os.startfile(p)                     # noqa: S606
        except Exception as e:  # noqa: BLE001
            _log("打开下载文件夹失败：%r" % (e,))

    def open_subject_folder(self, subject):
        d = os.path.join(self.desktop, subject)
        try:
            os.makedirs(d, exist_ok=True)
            os.startfile(d)                     # noqa: S606
        except Exception as e:  # noqa: BLE001
            _log("打开科目文件夹失败：%r" % (e,))

    # ============================================================ 主界面
    def open_main(self):
        from .ui_main import MainWindow
        if self.main_window and self.main_window.alive():
            self.main_window.show()
            return
        self.main_window = MainWindow(self)
        self.main_window.show()

    def open_settings(self):
        from .ui_settings import SettingsWindow
        if self.settings_window and self.settings_window.alive():
            self.settings_window.show()
            return
        self.settings_window = SettingsWindow(self)
        self.settings_window.show()

    def refresh_main(self):
        if self.main_window and self.main_window.alive():
            try:
                self.main_window.refresh()
            except Exception:
                pass

    def apply_config(self, new_cfg):
        """设置界面保存后调用。"""
        old_desktop = self.desktop
        old_interval = self.watcher.interval if self.watcher else 1.0
        self.cfg.update(new_cfg)
        config.save(self.cfg)
        self.desktop = self.cfg.get("desktop_path") or winapi.get_desktop_path()
        if self.desktop != old_desktop:
            self.lesson_shortcuts.clear()
            self.lesson_shortcuts.desktop = os.path.abspath(self.desktop)
            self._lesson_shortcut_subject = None
        if not self.cfg.get("lesson_shortcuts"):
            self.lesson_shortcuts.clear()
            self._lesson_shortcut_subject = None
        self.lesson_shortcuts.use_symlinks = bool(
            self.cfg.get("lesson_use_symlinks"))
        self._lesson_shortcut_refresh.set()
        self._start_lesson_shortcut_worker()
        if self.watcher:
            self.watcher.set_paused(bool(self.cfg.get("paused")))
            if abs(float(self.cfg.get("watch_interval") or 1.0) - old_interval) > 1e-6:
                self.watcher.set_interval(float(self.cfg["watch_interval"]))
            if self.desktop != old_desktop:
                self.watcher.set_desktop(self.desktop)
            if self.dl_watcher:
                self.dl_watcher.set_interval(float(self.cfg.get("watch_interval") or 1.0))
        self._sync_downloads_watcher()
        self._sync_classisland_ipc()
        self._sync_autostart()
        if self.tray:
            self.ui_thread.post(
                lambda: self.tray.set_paused(bool(self.cfg.get("paused"))))
        self.refresh_main()

    # ============================================================ 新文件
    def _on_new_file(self, path, size, mtime, origin="桌面"):
        if self._closing:
            return
        now = time.time()
        if now - self._recent.get(path, 0) < 30:
            return
        self._recent[path] = now
        if len(self._recent) > 200:
            for k in sorted(self._recent, key=self._recent.get)[:100]:
                self._recent.pop(k, None)
        self._detect_q.put((path, size, mtime, origin))

    def _detect_loop(self):
        while True:
            item = self._detect_q.get()
            if item is None:
                return
            try:
                self._handle_new_file(*item)
            except Exception:
                _log(traceback.format_exc())

    def _handle_new_file(self, path, size, mtime, source="桌面"):
        if self.cfg.get("paused"):
            return
        name = os.path.basename(path)
        mode = self.cfg.get("detect_mode", "smart")

        # 快捷方式、临时文件一律不打扰
        if config.is_shortcut(name):
            _log("忽略（快捷方式）：%s" % name)
            return

        kind = config.file_kind(name)
        scoped = config.in_scope(name, self.cfg)

        src_drive = None
        if source == "桌面" and mode in ("smart", "usb"):
            found = usbscan.find_source(name, size)
            src_drive = found[0] if found else None
        from_usb = bool(src_drive)

        subject, reason = config.suggest_subject(name, self.cfg)
        kw_subject, kw_score = config.keyword_hit(name, self.cfg)

        # ClassIsland 联动：正在上的课优先于文件名推断
        lesson_subject = None
        lesson_info = None
        if self.cfg.get("classisland_enabled"):
            info = lesson.current(cfg=self.cfg, ipc=self.lesson_ipc)
            if info:
                lesson_info = info
                lesson_subject = info["subject"]
                subject = lesson_subject
                reason = "来自 ClassIsland 当前课程"

        # 认不出科目时，是否值得开口问老师
        ask = (not subject) and scoped and bool(self.cfg.get("ask_unknown", True))

        if mode == "usb":
            if not from_usb:
                _log("忽略（非 U 盘来源）：%s" % name)
                return
        elif mode == "smart":
            if not (from_usb or subject or ask):
                _log("忽略（无明确科目特征，且「%s」不在关注类型内）：%s"
                     % (config.kind_label(kind), name))
                return
        elif mode == "off":
            return

        origin = ("U 盘 %s" % src_drive.rstrip("\\")) if from_usb else source
        if (lesson_subject and scoped
                and self.cfg.get("classisland_auto")):
            if self._route_ai_lesson_check(
                    path, size, kind, origin, reason, lesson_info):
                return
            _log("自动归档：%s（来源 %s）→ %s（ClassIsland 当前课程）"
                 % (name, origin, subject))
            self._spawn(self._move_file, path, subject, origin, True)
            return
        in_class = bool(
            lesson_info and lesson_info.get("segment") == "class")
        if self._route_ai_file_suggestion(
                path, size, kind, origin, subject, reason, ask,
                allow_auto_move=not in_class):
            return
        if subject:
            _log("提醒：%s（来源 %s，建议 %s）" % (name, origin, subject))
            self._show_file_bubble(path, size, subject, reason, origin, kind)
        elif ask:
            _log("询问：%s（来源 %s，%s，未认出科目）"
                 % (name, origin, config.kind_label(kind)))
            self._show_ask_bubble(path, size, origin, kind)
        else:
            _log("忽略（无明确科目特征）：%s" % name)

    # ---------------------------------------------------- AI 课程校验
    def _ai_lesson_enabled(self):
        return bool(self.cfg.get("ai_enabled")
                    and self.cfg.get("lesson_ai_verify"))

    def _route_ai_lesson_check(self, path, size, kind, origin, reason,
                               info):
        """Return True when AI lesson validation owns this file."""
        if (not self._ai_lesson_enabled()
                or not info
                or info.get("segment") != "class"):
            return False
        key = str(info.get("window") or info.get("start") or "")
        schedule_subject = str(info.get("subject") or "")
        record = {
            "path": path,
            "size": size,
            "kind": kind,
            "origin": origin,
            "reason": reason,
            "schedule_subject": schedule_subject,
        }
        show_as_manual = False
        with self._ai_lesson_lock:
            if key in self._ai_lesson_choices:
                choice = self._ai_lesson_choices[key]
                if choice:
                    self._spawn(self._move_file, path, choice, origin, True)
                else:
                    show_as_manual = True
                first = False
            else:
                self._ai_lesson_pending.setdefault(key, []).append(record)
                first = key not in self._ai_lesson_asking
                if first:
                    self._ai_lesson_asking.add(key)
                choice = None
        if show_as_manual:
            self._show_file_bubble(
                path, size, schedule_subject, reason, origin, kind)
        elif first:
            _log("AI 课程校验：等待 %s 的分类结果" % os.path.basename(path))
            self._spawn(
                self._request_ai_lesson_check, key, schedule_subject)
        return True

    def _request_ai_lesson_check(self, lesson_key, schedule_subject):
        client = ai_suggest.AIClient(
            self.cfg.get("ai_url"), self.cfg.get("ai_model"),
            self.cfg.get("ai_api_key"))
        with self._ai_lesson_lock:
            pending = list(self._ai_lesson_pending.get(lesson_key) or [])
        if not pending:
            with self._ai_lesson_lock:
                self._ai_lesson_asking.discard(lesson_key)
            return
        first = pending[0]
        try:
            result = client.suggest(
                os.path.basename(first["path"]),
                os.path.abspath(first["path"]),
                config.subject_names(self.cfg),
            )
        except Exception as exc:  # noqa: BLE001
            _log("AI 分类请求失败：%r" % (exc,))
            result = None
        ask_threshold, _auto_threshold = config.ai_confidence_thresholds(
            self.cfg)
        if result and result["confidence"] > ask_threshold:
            self._show_ai_lesson_choice(
                lesson_key, schedule_subject, result["subject"],
                result["confidence"])
            return
        _log("AI 分类把握度不足或失败，回退到普通提醒：%r" % (result,))
        self._fallback_ai_lesson(lesson_key)

    def _show_ai_lesson_choice(self, lesson_key, schedule_subject,
                               ai_subject, confidence):
        with self._ai_lesson_lock:
            if (lesson_key in self._ai_lesson_choices
                    or lesson_key not in self._ai_lesson_asking):
                return
        spec = {
            "title": "确认本节课科目",
            "body": ["请选择本节课使用的科目。"],
            "hint": "AI 建议：%s · 把握程度 %d%%" % (
                ai_subject, round(confidence)),
            "buttons": [
                {"id": "ai_none", "text": "都不是", "kind": "ghost"},
                {"id": "lesson_schedule",
                 "text": "课表：%s" % schedule_subject, "kind": "primary"},
                {"id": "lesson_ai",
                 "text": "AI：%s" % ai_subject, "kind": "primary"},
            ],
            "accent": "#2B6CB0",
        }

        def action(aid, win):
            if aid == "lesson_schedule":
                choice = schedule_subject
            elif aid == "lesson_ai":
                choice = ai_subject
            elif aid == "ai_none":
                choice = None
            else:
                return
            win.begin_close()
            self._apply_ai_lesson_choice(lesson_key, choice)

        self._show(
            spec, duration=0, on_action=action, centered=True,
            overlay=True, closable_override=False)

    def _apply_ai_lesson_choice(self, lesson_key, choice):
        with self._ai_lesson_lock:
            pending = self._ai_lesson_pending.pop(lesson_key, [])
            self._ai_lesson_choices[lesson_key] = choice or None
            self._ai_lesson_asking.discard(lesson_key)
            if len(self._ai_lesson_choices) > 30:
                for old_key in list(self._ai_lesson_choices)[:-20]:
                    self._ai_lesson_choices.pop(old_key, None)
        self._lesson_shortcut_refresh.set()
        _log("AI 课程校验选择：%s -> %s"
             % (lesson_key, choice or "本节课不自动移动"))
        for record in pending:
            if choice:
                self._spawn(
                    self._move_file, record["path"], choice,
                    record["origin"], True)
            else:
                self._show_ask_bubble(
                    record["path"], record["size"], record["origin"],
                    record["kind"])

    def _fallback_ai_lesson(self, lesson_key):
        with self._ai_lesson_lock:
            pending = self._ai_lesson_pending.pop(lesson_key, [])
            self._ai_lesson_choices[lesson_key] = None
            self._ai_lesson_asking.discard(lesson_key)
        for record in pending:
            self._show_file_bubble(
                record["path"], record["size"],
                record["schedule_subject"],
                "AI 把握度不足，请手动确认", record["origin"],
                record["kind"])

    def _route_ai_file_suggestion(self, path, size, kind, origin,
                                  fallback_subject, fallback_reason, ask,
                                  allow_auto_move=True):
        """Return True when an asynchronous AI suggestion owns the file."""
        if not self.cfg.get("ai_enabled"):
            return False
        self._spawn(
            self._request_ai_file_suggestion,
            path, size, kind, origin, fallback_subject,
            fallback_reason, ask, allow_auto_move)
        return True

    def _request_ai_file_suggestion(self, path, size, kind, origin,
                                    fallback_subject, fallback_reason,
                                    ask, allow_auto_move=True):
        try:
            result = ai_suggest.AIClient(
                self.cfg.get("ai_url"), self.cfg.get("ai_model"),
                self.cfg.get("ai_api_key")).suggest(
                    os.path.basename(path), os.path.abspath(path),
                    config.subject_names(self.cfg))
        except Exception as exc:  # noqa: BLE001
            _log("AI 文件建议请求失败：%r" % (exc,))
            result = None
        if result:
            _ask_threshold, auto_threshold = config.ai_confidence_thresholds(
                self.cfg)
            if (allow_auto_move
                    and result["confidence"] > auto_threshold):
                _log("非上课时 AI 分类把握度超过自动归档阈值 %d%%：%s"
                     % (auto_threshold, result["subject"]))
                self._move_file(
                    path, result["subject"], origin, auto=True)
                return
            reason = "AI 建议 · 把握程度 %d%%" % round(
                result["confidence"])
            self._show_file_bubble(
                path, size, result["subject"], reason, origin, kind)
            return
        if fallback_subject:
            self._show_file_bubble(
                path, size, fallback_subject, fallback_reason, origin, kind)
        elif ask:
            self._show_ask_bubble(path, size, origin, kind)
        else:
            _log("AI 无有效建议，且没有可用的本地分类：%s"
                 % os.path.basename(path))

    # ============================================================ 气泡
    def _character_path(self):
        """取当前形象的立绘；配了多张时每调一次换一张（用于气泡轮换）。"""
        cid = self.cfg.get("character") or "teacher_f"
        files = paths.character_files(cid)
        if not files:
            try:
                files = [paths.builtin_characters()[0][2]]
            except Exception:
                return None
        idx = self._char_rot % len(files)
        self._char_rot += 1
        return files[idx]

    def _play_sound(self):
        if not self.cfg.get("sound", True):
            return
        try:
            import winsound
            winsound.PlaySound("SystemAsterisk",
                               winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            pass

    def _show(self, spec, duration=None, on_action=None, centered=False,
              overlay=False, corner_override=None, topmost=True,
              closable_override=None):
        if not self.bubbles:
            return
        corner = corner_override or self.cfg.get("corner", "br")
        plain = bool(self.cfg.get("disable_personification"))
        spec = plain_spec(spec) if plain else dict(spec)
        spec.setdefault("accent", "#2F855A")
        if closable_override is not None:
            spec["closable"] = bool(closable_override)
        elif self.cfg.get("hide_dialog_close_button"):
            spec["closable"] = False
        else:
            spec.setdefault("closable", True)
        spec["show_character"] = not plain
        spec["character_path"] = None if plain else self._character_path()
        spec["flip"] = False if plain else corner in ("bl", "tl")
        dur = float(duration if duration is not None
                    else (self.cfg.get("duration") or 14))
        self._play_sound()

        def do():
            try:
                self.bubbles.show(spec, corner=corner, duration=dur,
                                  on_action=on_action, centered=centered,
                                  overlay=overlay, topmost=topmost)
            except Exception:
                _log(traceback.format_exc())

        if self.ui_thread and self.ui_thread.ready.is_set():
            self.ui_thread.post(do)
        else:
            _log("气泡未显示：UI 线程未就绪（ready=%s）"
                 % (self.ui_thread.ready.is_set() if self.ui_thread else None))

    # ---------------------------------------------------- 强制归档
    def force_archive(self):
        return bool(self.cfg.get("force_archive"))

    def _archive_spec(self, spec):
        """强制归档模式：去掉「稍后处理」，并隐藏右上角关闭键。"""
        if not self.force_archive():
            return spec
        spec = dict(spec)
        buttons = [b for b in (spec.get("buttons") or [])
                   if b.get("id") != "dismiss"]
        if not buttons:
            # 设置里把两枚按钮都关掉时，至少留一个出口，避免气泡锁死
            buttons = [{"id": "other", "text": "放置在其他文件夹",
                        "kind": "primary"}]
        spec["buttons"] = buttons
        spec["closable"] = False
        return spec

    def _archive_duration(self, duration=None):
        """强制归档时气泡不自动消失，必须由老师处理。"""
        return 0 if self.force_archive() else duration

    def _show_file_bubble(self, path, size, subject, reason, origin, kind=""):
        name = os.path.basename(path)
        body = ["《%s》" % config.short_name(name, 34),
                "大小 %s · 来自 %s" % (config.human_size(size), origin)]
        buttons = []
        exists = config.subject_exists(self.cfg, subject) if subject else False
        if subject and self.cfg.get("show_move_button", True):
            label = ("移动到「%s」" % subject) if exists else ("新建「%s」并移入" % subject)
            buttons.append({"id": "move", "text": label, "kind": "primary"})
        if self.cfg.get("show_open_button", True):
            buttons.append({"id": "other", "text": "放置在其他文件夹", "kind": "ghost"})
        buttons.append({"id": "dismiss", "text": "稍后处理", "kind": "ghost"})

        if subject:
            hint = ("建议归档到「%s」文件夹 · %s" % (subject, reason)) if reason \
                else ("建议归档到「%s」文件夹" % subject)
            title = "老师好呀，发现一个新文件"
        else:
            hint = "暂时没认出科目，可在设置里补充关键词"
            title = "老师好呀，这个文件放哪儿呢"
        body.append("")

        spec = {
            "title": title,
            "body": body,
            "hint": hint,
            "buttons": buttons,
            "accent": "#2F855A" if subject else "#B7791F",
        }

        def action(aid, win):
            if aid == "move" and subject:
                win.begin_close()
                self._spawn(self._move_file, path, subject, origin)
            elif aid == "other":
                win.begin_close()
                self._ui(lambda: self.open_picker(path, size, origin, kind))

        self._show(self._archive_spec(spec),
                   duration=self._archive_duration(), on_action=action)

    # ---------------------------------------------------- 认不出科目时询问
    def _show_ask_bubble(self, path, size, origin, kind):
        """认不出科目：问老师这个文件该放进哪个文件夹。"""
        name = os.path.basename(path)
        body = ["《%s》" % config.short_name(name, 34),
                "大小 %s · 来自 %s · %s"
                % (config.human_size(size), origin, config.kind_label(kind)),
                ""]
        buttons = [{"id": "pick", "text": "选择文件夹…", "kind": "primary"},
                   {"id": "open", "text": "打开桌面", "kind": "ghost"},
                   {"id": "dismiss", "text": "稍后处理", "kind": "ghost"}]
        spec = {
            "title": "老师，这个文件放在哪儿呢？",
            "body": body,
            "hint": "我没认出它属于哪一科，帮我选一个文件夹吧",
            "buttons": buttons,
            "accent": "#B7791F",
        }

        def action(aid, win):
            if aid == "pick":
                win.begin_close()
                self._ui(lambda: self.open_picker(path, size, origin, kind))
            elif aid == "open":
                win.begin_close()
                self.open_desktop()

        self._show(self._archive_spec(spec),
                   duration=self._archive_duration(), on_action=action)

    def open_picker(self, path, size=0, origin="", kind="", on_done=None):
        """打开「选择归档文件夹」窗口（必须在 tkinter 主线程调用）。"""
        from .ui_pick import FolderPicker
        if self.picker_window and self.picker_window.alive():
            self.picker_window.set_file(path, size, origin, kind, on_done)
            self.picker_window.show()
            return
        try:
            self.picker_window = FolderPicker(self, path, size, origin, kind,
                                              on_done)
        except Exception:
            _log(traceback.format_exc())
            return
        self.picker_window.show()

    def place_file(self, src, subject, origin="", remember_ext=False):
        """老师选好文件夹后：记下选择（可选）并把文件移过去。"""
        if remember_ext and subject:
            if config.remember_ext_subject(self.cfg, src, subject):
                config.save(self.cfg)
                _log("记住类型映射：%s -> %s"
                     % (config.file_ext(src) or "?", subject))
        self._spawn(self._move_file, src, subject, origin)

    def _unique_target(self, dst_dir, filename):
        target = os.path.join(dst_dir, filename)
        if not os.path.exists(target):
            return target
        stem, ext = os.path.splitext(filename)
        for i in range(2, 1000):
            cand = os.path.join(dst_dir, "%s (%d)%s" % (stem, i, ext))
            if not os.path.exists(cand):
                return cand
        return target

    def _claim_first_auto_archive(self, subject):
        """Return True once for the first successful automatic archive."""
        with self._lesson_first_lock:
            seen = self.cfg.get("lesson_first_archive_subjects")
            if not isinstance(seen, list):
                seen = []
            seen = list(seen)
            if subject in seen:
                return False
            seen.append(subject)
            self.cfg["lesson_first_archive_subjects"] = seen
            config.save(self.cfg)
            return True

    def _refresh_active_shortcuts(self):
        if not (self.cfg.get("classisland_enabled")
                and self.cfg.get("lesson_shortcuts")
                and (not self.lesson_shortcuts.use_symlinks
                     or winapi.is_admin())):
            return
        info = lesson.current(cfg=self.cfg, ipc=self.lesson_ipc)
        subject = self._shortcut_subject_for_lesson(info)
        with self._lesson_shortcut_lock:
            if subject:
                self.lesson_shortcuts.refresh(
                    subject,
                    self.cfg.get("lesson_shortcut_count", 5),
                    bool(self.cfg.get("lesson_sort_shortcuts")),
                    preserve_extra=bool(
                        self.cfg.get("lesson_auto_extra_shortcuts")))
            else:
                self.lesson_shortcuts.clear()
            self._lesson_shortcut_subject = subject or None

    def _prepare_link_after_copy(self, record):
        if not (self.cfg.get("classisland_enabled")
                and self.cfg.get("lesson_shortcuts")
                and (not self.lesson_shortcuts.use_symlinks
                     or winapi.is_admin())):
            return False
        info = lesson.current(cfg=self.cfg, ipc=self.lesson_ipc)
        subject = self._shortcut_subject_for_lesson(info)
        if not subject or subject != record["subject"]:
            return False
        sort_by_modified = bool(self.cfg.get("lesson_sort_shortcuts"))
        with self._lesson_shortcut_lock:
            if (record.get("auto")
                    and info.get("segment") == "class"
                    and self.cfg.get("lesson_auto_extra_shortcuts")):
                link = self.lesson_shortcuts.add_extra(
                    subject, record["target"], sort_by_modified,
                    self.cfg.get("lesson_shortcut_count", 5))
                return bool(link)
            links = self.lesson_shortcuts.refresh(
                subject, self.cfg.get("lesson_shortcut_count", 5),
                sort_by_modified,
                preserve_extra=bool(
                    self.cfg.get("lesson_auto_extra_shortcuts")))
            return bool(links)

    def _shortcut_subject_for_lesson(self, info):
        if not info:
            return ""
        schedule_subject = str(info.get("subject") or "")
        key = str(info.get("window") or info.get("start") or "")
        with self._ai_lesson_lock:
            if key in self._ai_lesson_choices:
                return self._ai_lesson_choices[key] or ""
        return schedule_subject

    def _show_desktop_reset(self, subject):
        """Short, non-topmost confirmation after a lesson shortcut rebuild."""
        self._show({
            "title": "桌面已重置",
            "body": ["当前科目：%s" % subject,
                     "课时快捷方式已重新创建并刷新"],
            "hint": "可以关闭此提醒，桌面仍会保持最新状态",
            "buttons": [{"id": "dismiss", "text": "知道了",
                         "kind": "primary"}],
            "accent": "#2B6CB0",
            "closable": True,
        }, duration=8, corner_override="br", topmost=False,
           closable_override=True)

    def _enqueue_pending_move(self, record):
        with self._pending_unlock_lock:
            source_key = os.path.normcase(os.path.abspath(record["src"]))
            self._pending_unlock = [
                item for item in self._pending_unlock
                if os.path.normcase(os.path.abspath(item["src"]))
                != source_key
            ]
            self._pending_unlock.append(record)
        self._unlock_event.set()
        _log("等待解锁后删除源文件：%s" % record["src"])

    def _remove_pending_move(self, record):
        with self._pending_unlock_lock:
            self._pending_unlock = [
                item for item in self._pending_unlock if item is not record]

    def _restore_hidden_pending_sources(self):
        with self._pending_unlock_lock:
            pending = list(self._pending_unlock)
        for record in pending:
            if record.get("hidden") and os.path.exists(record["src"]):
                winapi.set_file_hidden(record["src"], False)

    def _retry_pending_move(self, record):
        if time.monotonic() < float(record.get("delete_after") or 0):
            return False
        status = fileops.remove_verified_source(
            record["src"], record["target"])
        if status == "changed":
            fileops.copy_replace_verified(record["src"], record["target"])
            status = fileops.remove_verified_source(
                record["src"], record["target"])
        if status not in ("removed", "missing"):
            return False
        self._remove_pending_move(record)
        self._finish_archive(record)
        return True

    def _finish_archive(self, record):
        src = record["src"]
        target = record["target"]
        subject = record["subject"]
        auto = bool(record.get("auto"))
        notify = bool(record.get("notify", True))
        config.append_history(os.path.basename(target), subject)
        if self.watcher:
            self.watcher.rescan()
        if self.dl_watcher:
            self.dl_watcher.rescan()
        if not record.get("link_ready"):
            self._refresh_active_shortcuts()
        self._ui(self.refresh_main)
        _log("已移动：%s -> %s" % (src, target))
        if not notify:
            return
        first_auto = bool(auto and self._claim_first_auto_archive(subject))
        compact = bool(self.cfg.get("lesson_compact_reminders", True))
        strong = first_auto or bool(auto and not compact)
        body = [
            "文件已移入桌面上对应科目文件夹，但您仍然可在「%s」课时"
            "通过桌面快捷方式打开" % subject,
        ]
        spec = {
            "title": "归档完成",
            "body": body,
            "hint": "文件：%s" % config.short_name(
                os.path.basename(target), 42),
            "buttons": [
                {"id": "open", "text": "打开「%s」" % subject, "kind": "ghost"},
                {"id": "cancel_archive", "text": "取消归档", "kind": "ghost"},
                {"id": "dismiss", "text": "完成", "kind": "primary"},
            ],
            "accent": "#2F855A",
        }
        if first_auto:
            spec["checkbox"] = {
                "id": "compact",
                "text": "下次仅在右下角提醒",
                "checked": compact,
            }

        def action(aid, win):
            if aid == "open":
                win.begin_close()
                self.open_subject_folder(subject)
            elif aid == "cancel_archive":
                win.begin_close()
                self._spawn(self._undo_move, target, src, subject)
            elif aid == "checkbox":
                box = win.spec.get("checkbox")
                if isinstance(box, dict):
                    self.cfg["lesson_compact_reminders"] = bool(
                        box.get("checked"))
                    config.save(self.cfg)

        self._show(
            spec,
            duration=0 if first_auto else 9,
            on_action=action,
            centered=strong,
            overlay=strong,
            corner_override="br" if auto and not strong else None,
        )

    def _show_move_error(self, src, subject, exc):
        self._show({
            "title": "没能移过去",
            "body": ["《%s》" % config.short_name(os.path.basename(src)),
                     "目标：%s" % subject, "原因：%s" % exc],
            "hint": "原文件保持不变，可稍后重试",
            "buttons": [
                {"id": "open", "text": "打开桌面", "kind": "primary"},
                {"id": "dismiss", "text": "知道了", "kind": "ghost"},
            ],
            "accent": "#C53030",
        }, duration=16, on_action=lambda aid, win: (
            win.begin_close(), self.open_desktop())
            if aid == "open" else None)

    def _stage_move(self, src, subject, origin="", auto=False,
                    notify=True):
        target = os.path.join(self.desktop, subject, os.path.basename(src))
        fileops.copy_replace_verified(src, target)
        record = {
            "src": src,
            "target": target,
            "subject": subject,
            "origin": origin,
            "auto": bool(auto),
            "notify": bool(notify),
            "hidden": bool(self.cfg.get("hide_before_delete")),
        }
        record["link_ready"] = self._prepare_link_after_copy(record)
        if record["hidden"]:
            if not fileops.files_match(src, target):
                fileops.copy_replace_verified(src, target)
            if not winapi.set_file_hidden(src, True):
                raise OSError("无法隐藏原文件")
            record["delete_after"] = (
                time.monotonic() + HIDE_DELETE_DELAY_SECONDS)
            self._enqueue_pending_move(record)
            return "pending"
        status = fileops.remove_verified_source(src, target)
        if status == "changed":
            fileops.copy_replace_verified(src, target)
            status = fileops.remove_verified_source(src, target)
        if status in ("removed", "missing"):
            self._finish_archive(record)
            return "done"
        self._enqueue_pending_move(record)
        return "pending"

    def _undo_move(self, target, src, subject):
        if not os.path.isfile(target):
            self._show({
                "title": "无法取消归档",
                "body": ["归档后的文件已经不在原位置。"],
                "hint": "请到「%s」文件夹里检查" % subject,
                "buttons": [{"id": "dismiss", "text": "知道了",
                             "kind": "primary"}],
                "accent": "#C53030",
            }, duration=8)
            return
        try:
            source_dir = os.path.dirname(src)
            os.makedirs(source_dir, exist_ok=True)
            returned = self._unique_target(
                source_dir, os.path.basename(target))
            fileops.copy_replace_verified(target, returned)
            status = fileops.remove_verified_source(target, returned)
            if status not in ("removed", "missing"):
                try:
                    os.remove(returned)
                except OSError:
                    pass
                raise OSError("归档后的文件仍在使用中，请稍后再试")
        except Exception as exc:  # noqa: BLE001
            _log("取消归档失败：%r" % (exc,))
            self._show({
                "title": "取消归档失败",
                "body": ["文件仍留在「%s」文件夹。" % subject],
                "hint": str(exc),
                "buttons": [{"id": "dismiss", "text": "知道了",
                             "kind": "primary"}],
                "accent": "#C53030",
            }, duration=10)
            return
        config.remove_last_history(os.path.basename(target), subject)
        if self.watcher:
            self.watcher.rescan()
        if self.dl_watcher:
            self.dl_watcher.rescan()
        self._refresh_active_shortcuts()
        self._ui(self.refresh_main)
        _log("取消归档：%s -> %s" % (target, returned))
        self._show({
            "title": "已取消归档",
            "body": ["《%s》已移回原位置。" % config.short_name(
                os.path.basename(returned))],
            "hint": "归档历史中的这条记录也已移除",
            "buttons": [{"id": "dismiss", "text": "知道了",
                         "kind": "primary"}],
            "accent": "#2B6CB0",
        }, duration=7)

    def _move_file(self, src, subject, origin="", auto=False):
        where = "下载文件夹" if origin == "下载" else "桌面"
        if not os.path.exists(src):
            self._show({
                "title": "咦，文件不见了",
                "body": ["《%s》已经不在%s里了。" % (config.short_name(
                    os.path.basename(src)), where)],
                "hint": "可能已经被移动或删除",
                "buttons": [{"id": "dismiss", "text": "知道了", "kind": "primary"}],
                "accent": "#B7791F",
            }, duration=8)
            return
        try:
            status = self._stage_move(src, subject, origin, auto, notify=True)
        except Exception as e:  # noqa: BLE001
            _log("安全移动失败：%r" % (e,))
            self._show_move_error(src, subject, e)
            return
        _log("安全移动状态：%s（%s）" % (status, src))

    # ============================================================ 立即检测
    def check_now(self):
        if self.cfg.get("paused"):
            self._show({
                "title": "现在是暂停状态哦",
                "body": ["提醒已经被暂停了。"],
                "hint": "可以在托盘菜单或主界面里继续提醒",
                "buttons": [{"id": "dismiss", "text": "知道了", "kind": "primary"}],
                "accent": "#B7791F",
            }, duration=8)
            return
        items = []      # (full, name, subject, 来源)
        unknown = []    # (full, 来源)
        folders = [(self.desktop, "桌面")]
        if self.downloads_enabled():
            dl = self.downloads or self.resolve_downloads_path()
            if dl and dl != self.desktop:
                folders.append((dl, "下载"))
        for folder, source in folders:
            try:
                for entry in sorted(os.listdir(folder)):
                    full = os.path.join(folder, entry)
                    if not os.path.isfile(full):
                        continue
                    if entry.startswith(".") or entry.startswith("~"):
                        continue
                    if entry.lower() in ("desktop.ini", "thumbs.db"):
                        continue
                    if config.is_shortcut(entry):
                        continue
                    subject, reason = config.suggest_subject(entry, self.cfg)
                    if subject:
                        items.append((full, entry, subject, source))
                    elif config.in_scope(entry, self.cfg) \
                            and self.cfg.get("ask_unknown", True):
                        unknown.append((full, source))
            except Exception:
                _log(traceback.format_exc())
        if not items and not unknown:
            self._show({
                "title": "文件夹很整洁",
                "body": ["没有发现需要归档的文件。"],
                "hint": "把 U 盘里的文件复制到桌面，或下载新文件，我会立刻提醒您",
                "buttons": [{"id": "dismiss", "text": "好的", "kind": "primary"}],
                "accent": "#2F855A",
            }, duration=10)
            return
        buttons = []
        if items:
            buttons.append({"id": "archive", "text": "全部归档", "kind": "primary"})
        if unknown:
            buttons.append({"id": "pick", "text": "逐个选择…", "kind": "primary"})
        buttons.append({"id": "dismiss", "text": "稍后", "kind": "ghost"})

        names = ["《%s》→「%s」" % (config.short_name(n, 22), s)
                 for _f, n, s, _o in items[:4]]
        if len(items) > 4:
            names.append("…还有 %d 个" % (len(items) - 4))
        for full, _src in unknown[:3]:
            names.append("《%s》→ 需要您指定文件夹"
                         % config.short_name(os.path.basename(full), 22))
        if len(unknown) > 3:
            names.append("…还有 %d 个需要指定" % (len(unknown) - 3))
        title = "发现 %d 个文件还没归档" % (len(items) + len(unknown))
        spec = {
            "title": title,
            "body": names,
            "hint": ("需要我一次性把它们放进对应科目文件夹吗"
                     if not unknown else "认不出的文件需要您帮我选一下文件夹"),
            "buttons": buttons,
            "accent": "#B7791F",
        }

        def action(aid, win):
            if aid == "archive":
                win.begin_close()
                self._spawn(self._archive_all, items)
            elif aid == "pick":
                win.begin_close()
                queue = list(unknown)
                state = {"first": True}

                def step(subject=None):
                    if not state["first"] and not subject:
                        return          # 老师按了取消，不再追问下一个
                    state["first"] = False
                    while queue:
                        nxt, src_origin = queue.pop(0)
                        if not os.path.exists(nxt):
                            continue
                        try:
                            size = os.path.getsize(nxt)
                        except OSError:
                            size = 0
                        self.open_picker(
                            nxt, size, src_origin,
                            config.file_kind(os.path.basename(nxt)),
                            on_done=step)
                        return

                self._ui(step)

        self._show(self._archive_spec(spec),
                   duration=self._archive_duration(20), on_action=action)

    def _archive_all(self, items):
        done = 0
        pending = 0
        fail = 0
        for full, name, subject, origin in items:
            try:
                status = self._stage_move(
                    full, subject, origin, auto=False, notify=False)
                if status == "done":
                    done += 1
                else:
                    pending += 1
            except Exception as e:  # noqa: BLE001
                _log("归档失败 %s：%r" % (name, e))
                fail += 1
        if self.watcher:
            self.watcher.rescan()
        if self.dl_watcher:
            self.dl_watcher.rescan()
        self._ui(self.refresh_main)
        body = ["成功归档 %d 个文件" % done]
        if pending:
            body.append("有 %d 个文件将在解锁后完成归档" % pending)
        if fail:
            body.append("有 %d 个没能移动" % fail)
        self._show({
            "title": "批量归档完成",
            "body": body,
            "hint": "打开桌面可以检查一下",
            "buttons": [
                {"id": "open", "text": "打开桌面", "kind": "primary"},
                {"id": "dismiss", "text": "好", "kind": "ghost"},
            ],
            "accent": "#2F855A",
        }, duration=12, on_action=lambda aid, win: (
            win.begin_close(), self.open_desktop())
            if aid == "open" else None)

    # ============================================================ 首启动
    def first_run_greeting(self):
        self._show({
            "title": "老师您好，我是提醒小助手",
            "body": ["以后您把 U 盘里的文件复制到桌面，",
                     "我就会跳出来提醒您归档到对应的科目文件夹。"],
            "hint": "单击右下角托盘图标可以打开主界面或退出",
            "buttons": [
                {"id": "main", "text": "打开主界面", "kind": "primary"},
                {"id": "dismiss", "text": "知道啦", "kind": "ghost"},
            ],
            "accent": "#2B6CB0",
        }, duration=18, on_action=lambda aid, win: (
            win.begin_close(), self._ui(self.open_main))
            if aid == "main" else None)
