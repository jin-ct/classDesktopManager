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

from . import (ai_suggest, config, fileops, lesson, logging_setup, paths,
               usbscan, winapi)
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
    logging_setup.write(msg)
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
        if winapi.is_admin():
            self._repair_user_access()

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
            use_symlinks=bool(self.cfg.get("lesson_use_symlinks")),
            path_resolver=lambda subject: config.subject_path(
                self.cfg, subject))
        self.lesson_shortcuts.clear_stale()
        self._lesson_shortcut_stop = threading.Event()
        self._lesson_shortcut_refresh = threading.Event()
        self._lesson_shortcut_thread = None
        self._lesson_shortcut_subject = None
        self._lesson_shortcut_initialized = False
        self._lesson_shortcut_audit_tick = 0
        self._lesson_shortcut_lock = threading.RLock()
        self._lesson_first_lock = threading.RLock()
        self._ai_lesson_lock = threading.RLock()
        self._ai_lesson_choices = {}
        self._ai_lesson_pending = {}
        self._ai_lesson_asking = set()
        self._ai_lesson_checked = set()
        self._ai_lesson_deferred = {}
        self._ai_file_pending = {}
        self._ai_file_asking = set()
        self._ai_file_checked = set()
        self._ai_file_choices = {}
        self._ai_file_subject_checked = set()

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

    def _repair_user_access(self):
        """Repair ACLs created by older elevated versions, once."""
        if int(self.cfg.get("user_access_acl_version") or 0) >= 1:
            return
        ok = winapi.grant_current_user_access(
            paths.appdata_dir(), recursive=True)
        for name in config.subject_names(self.cfg):
            folder = config.subject_path(self.cfg, name)
            if os.path.isdir(folder):
                ok = winapi.grant_current_user_access(
                    folder, recursive=True) and ok
        if ok:
            self.cfg["user_access_acl_version"] = 1
            config.save(self.cfg)
            _log("已修复管理员创建文件的普通用户访问权限")

    # =============================================================== 启动
    def start(self):
        _log("启动：桌面目录 = %s" % self.desktop)
        self._cleanup_stale_copy_temps()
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

    def _cleanup_stale_copy_temps(self):
        removed = 0
        for name in config.subject_names(self.cfg):
            folder = config.subject_path(self.cfg, name)
            if os.path.isdir(folder):
                removed += fileops.cleanup_copy_temps(folder)
        if removed:
            _log("已清理上次中断留下的临时文件：%d 个" % removed)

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
        while not self._lesson_shortcut_stop.wait(1.0):
            try:
                self._sync_lesson_shortcuts_once()
            except Exception:
                _log("刷新课时快捷方式失败：\n%s" % traceback.format_exc())

    def _shortcuts_enabled(self):
        return bool(
            not bool(self.cfg.get("paused"))
            and self.cfg.get("classisland_enabled")
            and self.cfg.get("lesson_shortcuts")
            and (not self.lesson_shortcuts.use_symlinks
                 or winapi.is_admin()))

    def _sync_lesson_shortcuts_once(self):
        """Synchronize shortcuts using the state owned by every worker.

        The previous implementation kept ``last_subject`` only in this
        polling thread. A move could create/fill a link just before the first
        poll, and that poll would still believe the lesson was new and rebuild
        the set from scratch (dropping automatic extra links). Keeping the
        observed subject under the shared lesson-shortcut lock makes archive
        and polling updates one serialized, coherent state machine.
        """
        if not self._shortcuts_enabled():
            with self._lesson_shortcut_lock:
                if (self._lesson_shortcut_initialized
                        or self._lesson_shortcut_subject):
                    self.lesson_shortcuts.clear()
                    self._lesson_shortcut_subject = None
                    self._lesson_shortcut_initialized = False
                    self._lesson_shortcut_audit_tick = 0
            return False

        info = lesson.current(cfg=self.cfg, ipc=self.lesson_ipc)
        subject = self._shortcut_subject_for_lesson(info)
        subject_changed = False
        with self._lesson_shortcut_lock:
            previous = self._lesson_shortcut_subject or ""
            subject_changed = (
                not self._lesson_shortcut_initialized
                or (subject or "") != previous
            )
            force_refresh = self._lesson_shortcut_refresh.is_set()
            self._lesson_shortcut_refresh.clear()
            if not subject_changed and not force_refresh:
                # The once-a-second loop is cheap, but reconciling every tick
                # is unnecessary. A five-second audit still notices a link
                # removed by Explorer, a file renamed/moved inside the folder,
                # or a transient creation failure without relying only on a
                # timetable transition.
                audit_tick = getattr(
                    self, "_lesson_shortcut_audit_tick", 0) + 1
                self._lesson_shortcut_audit_tick = audit_tick
                if audit_tick < 5:
                    return False
            self._lesson_shortcut_audit_tick = 0
            self._lesson_shortcut_subject = subject or None
            self._lesson_shortcut_initialized = True
            if subject:
                links = self.lesson_shortcuts.refresh(
                    subject,
                    self.cfg.get("lesson_shortcut_count", 5),
                    bool(self.cfg.get("lesson_sort_shortcuts")),
                    preserve_extra=bool(
                        not subject_changed
                        and self.cfg.get("lesson_auto_extra_shortcuts")))
                _log("课时快捷方式：%s，共 %d 个"
                     % (subject, len(links)))
                if getattr(
                        self.lesson_shortcuts,
                        "last_refresh_incomplete", False):
                    self._lesson_shortcut_refresh.set()
            else:
                self.lesson_shortcuts.clear()
        if subject and subject_changed:
            self._show_desktop_reset(subject)
        return True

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
        d = config.subject_path(self.cfg, subject)
        try:
            os.makedirs(d, exist_ok=True)
            os.startfile(d)                     # noqa: S606
        except Exception as e:  # noqa: BLE001
            _log("打开科目文件夹失败：%r" % (e,))

    def open_file(self, path):
        try:
            os.startfile(path)                  # noqa: S606
        except Exception as e:  # noqa: BLE001
            _log("打开文件失败：%r" % (e,))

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
            with self._lesson_shortcut_lock:
                self.lesson_shortcuts.clear()
                self.lesson_shortcuts.desktop = os.path.abspath(self.desktop)
                self._lesson_shortcut_subject = None
                self._lesson_shortcut_initialized = False
                self._lesson_shortcut_audit_tick = 0
        if not self.cfg.get("lesson_shortcuts"):
            with self._lesson_shortcut_lock:
                self.lesson_shortcuts.clear()
                self._lesson_shortcut_subject = None
                self._lesson_shortcut_initialized = False
                self._lesson_shortcut_audit_tick = 0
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
            lesson_key = str(
                lesson_info.get("window") or lesson_info.get("start") or "")
            with self._ai_lesson_lock:
                choice_known = lesson_key in self._ai_lesson_choices
                lesson_choice = self._ai_lesson_choices.get(lesson_key)
                subject_check_pending = bool(
                    lesson_key in self._ai_lesson_checked
                    and not choice_known)
            if choice_known:
                if lesson_choice:
                    if self._ai_file_enabled():
                        self._spawn(
                            self._move_file_then_validate_file,
                            path, size, kind, origin, reason, lesson_info,
                            lesson_choice)
                    else:
                        self._spawn(
                            self._move_file, path, lesson_choice, origin, True)
                else:
                    self._show_file_bubble(
                        path, size, subject, reason, origin, kind)
                return
            if self._ai_file_enabled() and subject_check_pending:
                # With both AI checks enabled the lesson-level decision owns
                # the effective subject. Hold later files until that decision
                # exists, so they are never sent to the timetable folder and
                # then moved a second time before the lesson is confirmed.
                self._defer_ai_lesson_file(
                    lesson_key, path, size, kind, origin, reason, lesson_info)
                return
            if (self._ai_lesson_enabled()
                    and self._claim_lesson_ai_check(lesson_key)):
                self._spawn(
                    self._move_first_file_then_validate,
                    path, size, kind, origin, reason, lesson_info)
                return
            if self._ai_file_enabled():
                _log("AI 单文件校验：先自动归档 %s → %s，再单独校验该文件"
                     % (name, subject))
                self._spawn(
                    self._move_file_then_validate_file,
                    path, size, kind, origin, reason, lesson_info, subject)
                return
            _log("自动归档：%s（来源 %s）→ %s（ClassIsland 当前课程）"
                 % (name, origin, subject))
            self._spawn(self._move_file, path, subject, origin, True)
            return
        in_class = bool(
            lesson_info and lesson_info.get("segment") == "class")
        if self._route_ai_file_suggestion(
                path, size, kind, origin, subject, reason, ask,
                allow_auto_move=not in_class,
                keyword_subject=kw_subject,
                force_ai=(
                    not in_class
                    and bool(self.cfg.get("ai_auto_move_non_lesson")))):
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

    def _ai_file_enabled(self):
        return bool(self.cfg.get("ai_enabled")
                    and self.cfg.get("lesson_ai_verify_each_file"))

    def _ai_file_state(self, name, factory):
        """Lazily create per-file AI state for lightweight/test App objects."""
        state = getattr(self, name, None)
        if state is None:
            state = factory()
            setattr(self, name, state)
        return state

    def _claim_lesson_ai_check(self, lesson_key):
        """Claim the single AI validation slot for this lesson window."""
        with self._ai_lesson_lock:
            if lesson_key in self._ai_lesson_checked:
                return False
            self._ai_lesson_checked.add(lesson_key)
            if len(self._ai_lesson_checked) > 30:
                for old_key in list(self._ai_lesson_checked)[:-20]:
                    self._ai_lesson_checked.discard(old_key)
        return True

    def _move_first_file_then_validate(
            self, path, size, kind, origin, reason, info):
        lesson_key = str(info.get("window") or info.get("start") or "")
        schedule_subject = str(info.get("subject") or "")
        _log("AI 课程校验：先自动归档首份文件 %s → %s"
             % (os.path.basename(path), schedule_subject))
        status = self._move_file(path, schedule_subject, origin, True)
        if status not in ("done", "pending", "hidden"):
            _log("AI 课程校验：首份文件未完成自动归档，本节课不再请求 AI"
                 "（状态=%s）" % status)
            if self._ai_file_enabled():
                # Do not leave later files waiting forever when the file that
                # owned the lesson-level check could not be archived.
                self._fallback_ai_lesson(lesson_key)
            return
        record = {
            "path": path,
            "target": os.path.join(
                config.subject_path(self.cfg, schedule_subject),
                os.path.basename(path)),
            "size": size,
            "kind": kind,
            "origin": origin,
            "reason": reason,
            "schedule_subject": schedule_subject,
            "target_subject": schedule_subject,
            "move_status": status,
        }
        # The lesson-level request below validates this file's subject. The
        # per-file validator must not ask about the very same file again.
        self._mark_file_subject_checked(record)
        _log("AI 课程校验：首份文件自动归档结束，开始本节课唯一一次 AI 请求")
        self._request_ai_lesson_check(
            lesson_key, schedule_subject, record)

    def _request_ai_lesson_check(
            self, lesson_key, schedule_subject, record=None):
        if not self._ai_lesson_enabled():
            _log("AI 课程校验：AI 总开关或课程校验开关已关闭，跳过")
            return
        source = record or {}
        self._mark_file_subject_checked(source)
        with self._ai_lesson_lock:
            if (lesson_key in self._ai_lesson_choices
                    or lesson_key in self._ai_lesson_asking):
                return
            self._ai_lesson_pending[lesson_key] = record
            self._ai_lesson_asking.add(lesson_key)
        _log("AI 课程校验：课表科目=%s，可选分类=%s，参考文件=%s"
             % (schedule_subject,
                ", ".join(config.subject_names(self.cfg)),
                os.path.basename((record or {}).get("path") or "")))
        client = ai_suggest.AIClient(
            self.cfg.get("ai_url"), self.cfg.get("ai_model"),
            self.cfg.get("ai_api_key"))
        try:
            result = client.suggest(
                os.path.basename(source.get("path") or ""),
                os.path.abspath(source.get("path") or ""),
                config.subject_names(self.cfg),
            )
        except Exception as exc:  # noqa: BLE001
            _log("AI 课程校验请求失败：%s" % exc)
            result = None
        ask_threshold, _auto_threshold = config.ai_confidence_thresholds(
            self.cfg)
        if result and result["confidence"] > ask_threshold:
            _log("AI 课程校验：返回科目=%s，把握程度=%d%%"
                 % (result["subject"], round(result["confidence"])))
            if result["subject"].strip() == schedule_subject.strip():
                _log("AI 课程校验：AI 科目与课表一致，沿用课表科目且不提醒")
                self._apply_ai_lesson_choice(
                    lesson_key, schedule_subject)
                return
            self._show_ai_lesson_choice(
                lesson_key, schedule_subject, result["subject"],
                result["confidence"])
            return
        _log("AI 课程校验：把握度不足或请求失败，本节课不再次请求")
        self._fallback_ai_lesson(lesson_key)

    def _show_ai_lesson_choice(self, lesson_key, schedule_subject,
                               ai_subject, confidence):
        with self._ai_lesson_lock:
            if (lesson_key in self._ai_lesson_choices
                    or lesson_key not in self._ai_lesson_asking):
                return
        spec = {
            "title": "确认本节课自动移动科目",
            "body": [
                "此处选择用于文件的自动移动。",
            ],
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
            record = self._ai_lesson_pending.pop(lesson_key, None)
            self._ai_lesson_choices[lesson_key] = choice or None
            self._ai_lesson_asking.discard(lesson_key)
            if len(self._ai_lesson_choices) > 30:
                for old_key in list(self._ai_lesson_choices)[:-20]:
                    self._ai_lesson_choices.pop(old_key, None)
        self._lesson_shortcut_refresh.set()
        _log("AI 课程校验选择：%s -> %s"
             % (lesson_key, choice or "本节课不自动移动"))
        if choice and record:
            scheduled = record.get("schedule_subject")
            target = record.get("target")
            if (choice != scheduled and target and os.path.isfile(target)):
                _log("AI 课程校验：纠正首份归档文件 %s → %s"
                     % (scheduled, choice))
                self._spawn(
                    self._relocate_lesson_file,
                    record, choice, scheduled)
            elif choice != scheduled:
                _log("AI 课程校验：首份归档文件已不存在，无法纠正 %s → %s"
                     % (scheduled, choice))
        self._resume_deferred_ai_lesson_files(lesson_key)

    def _relocate_lesson_file(self, record, choice, scheduled):
        """Move the first archived file and keep pending cleanup in sync."""
        self._relocate_ai_archived_file(
            record, choice, scheduled, "AI 课程校验：首份文件")

    def _relocate_ai_file(self, record, choice, current_subject):
        """Move one individually corrected file and update its cleanup job."""
        self._relocate_ai_archived_file(
            record, choice, current_subject, "AI 单文件校验：文件")

    def _relocate_ai_archived_file(
            self, record, choice, current_subject, log_prefix):
        old_target = str(record.get("target") or "")
        new_target = os.path.join(
            config.subject_path(self.cfg, choice), os.path.basename(old_target))
        pending = None
        old_delete_after = 0
        with self._pending_unlock_lock:
            for item in self._pending_unlock:
                if (os.path.normcase(os.path.abspath(item.get("target", "")))
                        == os.path.normcase(os.path.abspath(old_target))):
                    pending = item
                    break
            if pending is not None:
                old_delete_after = float(pending.get("delete_after") or 0)
                pending["delete_after"] = max(
                    time.monotonic() + 30, old_delete_after)

        status = self._move_file(
            old_target, choice,
            current_subject or record.get("origin") or "桌面", True)
        if status in ("done", "pending", "hidden"):
            if pending is not None:
                with self._pending_unlock_lock:
                    pending["target"] = new_target
                    pending["subject"] = choice
                    expected = pending.get("signatures")
                    if expected and os.path.isfile(new_target):
                        pending["signatures"] = (
                            expected[0], fileops.file_signature(new_target))
                    if old_delete_after:
                        pending["delete_after"] = old_delete_after
                    else:
                        pending.pop("delete_after", None)
                self._unlock_event.set()
            _log("%s纠正完成 %s（状态=%s）"
                 % (log_prefix, new_target, status))
            return
        if pending is not None:
            with self._pending_unlock_lock:
                if old_delete_after:
                    pending["delete_after"] = old_delete_after
                else:
                    pending.pop("delete_after", None)
            self._unlock_event.set()
        _log("%s纠正失败 %s → %s（状态=%s）"
             % (log_prefix, current_subject, choice, status))

    def _fallback_ai_lesson(self, lesson_key):
        with self._ai_lesson_lock:
            self._ai_lesson_pending.pop(lesson_key, None)
            self._ai_lesson_choices[lesson_key] = None
            self._ai_lesson_asking.discard(lesson_key)
        self._resume_deferred_ai_lesson_files(lesson_key)

    # ---------------------------------------------- AI 单文件校验
    def _ai_file_check_key(self, record):
        """Return a stable identity for one archived file validation job."""
        if not isinstance(record, dict):
            return ""
        cached = record.get("_ai_file_check_key")
        if cached:
            return cached
        target = str(record.get("target") or "")
        source = str(record.get("path") or target)
        if not source:
            return ""
        identity = os.path.normcase(os.path.abspath(source))
        try:
            stat = os.stat(target)
        except (OSError, ValueError):
            pass
        else:
            identity = "%s|%s|%s|%s|%s" % (
                os.path.normcase(os.path.abspath(target)),
                stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns,
                getattr(stat, "st_ino", 0))
        record["_ai_file_check_key"] = identity
        return identity

    def _mark_file_subject_checked(self, record):
        key = self._ai_file_check_key(record)
        if not key:
            return
        checked = self._ai_file_state(
            "_ai_file_subject_checked", set)
        with self._ai_lesson_lock:
            checked.add(key)
            if len(checked) > 200:
                for old_key in list(checked)[:-100]:
                    checked.discard(old_key)

    def _defer_ai_lesson_file(self, lesson_key, path, size, kind,
                              origin, reason, info):
        deferred = self._ai_file_state("_ai_lesson_deferred", dict)
        source_key = os.path.normcase(os.path.abspath(path))
        with self._ai_lesson_lock:
            choices = self._ai_file_state("_ai_lesson_choices", dict)
            if lesson_key in choices:
                # The worker may have completed the subject check between the
                # handler's first lock and this method. Dispatch immediately
                # instead of enqueuing after the resume pass has already run.
                resolved = True
                choice = choices.get(lesson_key)
            else:
                resolved = False
                choice = None
                queue = deferred.setdefault(lesson_key, [])
                if any(os.path.normcase(os.path.abspath(item[0]))
                       == source_key for item in queue):
                    return
                queue.append((
                    path, size, kind, origin, reason, dict(info or {})))
        if resolved:
            self._dispatch_after_lesson_subject(
                path, size, kind, origin, reason, info, choice)
            return
        _log("AI 单文件校验：等待当前科目校验完成后再处理 %s"
             % os.path.basename(path))

    def _dispatch_after_lesson_subject(
            self, path, size, kind, origin, reason, info, choice):
        if choice:
            _log("AI 单文件校验：当前科目已确认，恢复自动归档 %s → %s"
                 % (os.path.basename(path), choice))
            if self._ai_file_enabled():
                self._spawn(
                    self._move_file_then_validate_file,
                    path, size, kind, origin, reason, info, choice)
            else:
                self._spawn(
                    self._move_file, path, choice, origin, True)
            return
        subject = str((info or {}).get("subject") or "")
        _log("AI 单文件校验：当前科目未启用自动移动，恢复普通提醒 %s"
             % os.path.basename(path))
        self._show_file_bubble(path, size, subject, reason, origin, kind)

    def _resume_deferred_ai_lesson_files(self, lesson_key):
        """Dispatch files that arrived while the lesson subject was checking."""
        deferred = getattr(self, "_ai_lesson_deferred", None)
        if not deferred:
            return
        with self._ai_lesson_lock:
            queued = deferred.pop(lesson_key, [])
            choice = self._ai_lesson_choices.get(lesson_key)
        for path, size, kind, origin, reason, info in queued:
            self._dispatch_after_lesson_subject(
                path, size, kind, origin, reason, info, choice)

    def _move_file_then_validate_file(
            self, path, size, kind, origin, reason, info,
            destination_subject=None):
        name = os.path.basename(path)
        schedule_subject = str((info or {}).get("subject") or "")
        destination = str(
            destination_subject or schedule_subject)
        if not destination:
            _log("AI 单文件校验：缺少目标科目，跳过 %s" % name)
            return
        _log("AI 单文件校验：先自动归档 %s → %s" % (name, destination))
        status = self._move_file(path, destination, origin, True)
        if status not in ("done", "pending", "hidden"):
            _log("AI 单文件校验：文件未完成自动归档，跳过（%s，状态=%s）"
                 % (name, status))
            return
        record = {
            "path": path,
            "target": os.path.join(
                config.subject_path(self.cfg, destination), name),
            "size": size,
            "kind": kind,
            "origin": origin,
            "reason": reason,
            "schedule_subject": schedule_subject or destination,
            "target_subject": destination,
            "move_status": status,
        }
        _log("AI 单文件校验：归档结束，开始校验 %s 是否属于 %s"
             % (name, destination))
        self._request_ai_file_check(record)

    def _request_ai_file_check(self, record):
        """Ask AI about one already archived file against its actual target."""
        if not self._ai_file_enabled():
            _log("AI 单文件校验：AI 总开关或单文件校验开关已关闭，跳过")
            return
        if not isinstance(record, dict):
            return
        key = self._ai_file_check_key(record)
        pending = self._ai_file_state("_ai_file_pending", dict)
        asking = self._ai_file_state("_ai_file_asking", set)
        checked = self._ai_file_state("_ai_file_checked", set)
        already_subject_checked = self._ai_file_state(
            "_ai_file_subject_checked", set)
        with self._ai_lesson_lock:
            if (record.get("subject_checked")
                    or key in already_subject_checked):
                _log("AI 单文件校验：该文件已经校验过科目，跳过重复校验 %s"
                     % os.path.basename(str(record.get("path") or "")))
                return
            if key in checked:
                _log("AI 单文件校验：该文件已请求过，跳过重复请求 %s"
                     % os.path.basename(str(record.get("path") or "")))
                return
            checked.add(key)
            if len(checked) > 200:
                for old_key in list(checked)[:-100]:
                    checked.discard(old_key)
            pending[key] = record
            asking.add(key)

        current_subject = str(
            record.get("target_subject")
            or record.get("schedule_subject") or "")
        source_path = str(record.get("path") or "")
        _log("AI 单文件校验：当前科目=%s，可选分类=%s，校验文件=%s"
             % (current_subject, ", ".join(config.subject_names(self.cfg)),
                os.path.basename(source_path)))
        client = ai_suggest.AIClient(
            self.cfg.get("ai_url"), self.cfg.get("ai_model"),
            self.cfg.get("ai_api_key"))
        try:
            result = client.suggest(
                os.path.basename(source_path),
                os.path.abspath(source_path or current_subject),
                config.subject_names(self.cfg),
            )
        except Exception as exc:  # noqa: BLE001
            _log("AI 单文件校验请求失败：%s" % exc)
            result = None
        if not result:
            _log("AI 单文件校验：请求失败或无有效结果，保持 %s 的现有位置"
                 % source_path)
            self._apply_ai_file_choice(key, None, keep=True)
            return
        ai_subject = str(result["subject"])
        confidence = result["confidence"]
        if ai_subject.strip() == current_subject.strip():
            _log("AI 单文件校验：AI 科目与当前科目一致（把握程度=%d%%），"
                 "不提醒并保留 %s" % (round(confidence), ai_subject))
            self._apply_ai_file_choice(key, current_subject)
            return
        threshold = config.ai_file_confidence_threshold(self.cfg)
        if confidence > threshold:
            _log("AI 单文件校验：返回科目=%s，把握程度=%d%%，超过独立阈值"
                 " %d%%，全屏询问该文件" % (
                     ai_subject, round(confidence), threshold))
            self._show_ai_file_choice(
                key, current_subject, ai_subject, confidence)
            return
        _log("AI 单文件校验：返回科目=%s，把握程度=%d%%，未超过独立阈值"
             " %d%%，保持当前科目 %s" % (
                 ai_subject, round(confidence), threshold, current_subject))
        self._apply_ai_file_choice(key, None, keep=True)

    def _show_ai_file_choice(self, check_key, current_subject,
                             ai_subject, confidence):
        with self._ai_lesson_lock:
            pending = getattr(self, "_ai_file_pending", {})
            asking = getattr(self, "_ai_file_asking", set())
            if check_key not in asking:
                return
            record = pending.get(check_key, {})
        name = os.path.basename(str(
            record.get("path") or record.get("target") or ""))
        scheduled = str(
            record.get("schedule_subject") or current_subject)
        if current_subject.strip() == scheduled.strip():
            current_label = "课表：%s" % current_subject
        else:
            current_label = "当前：%s" % current_subject
        spec = {
            "title": "确认该文件的自动移动科目",
            "body": [
                "《%s》" % config.short_name(name, 34),
                "AI 判断该文件可能不属于「%s」，请选择用于该文件的"
                "自动移动科目；选择「都不是」会取消移动并放回桌面。"
                % current_subject,
            ],
            "hint": "AI 建议：%s · 把握程度 %d%%" % (
                ai_subject, round(confidence)),
            "buttons": [
                {"id": "ai_none", "text": "都不是", "kind": "ghost"},
                {"id": "lesson_schedule",
                 "text": current_label, "kind": "primary"},
                {"id": "lesson_ai",
                 "text": "AI：%s" % ai_subject, "kind": "primary"},
            ],
            "accent": "#2B6CB0",
        }

        def action(aid, win):
            if aid in ("lesson_schedule", "file_schedule"):
                choice = current_subject
            elif aid in ("lesson_ai", "file_ai"):
                choice = ai_subject
            elif aid == "ai_none":
                choice = None
            else:
                return
            win.begin_close()
            self._apply_ai_file_choice(check_key, choice)

        self._show(
            spec, duration=0, on_action=action, centered=True,
            overlay=True, closable_override=False)

    def _apply_ai_file_choice(self, check_key, choice, keep=False):
        """Apply a decision to one file only; lesson-wide state is untouched."""
        with self._ai_lesson_lock:
            pending = self._ai_file_state("_ai_file_pending", dict)
            asking = self._ai_file_state("_ai_file_asking", set)
            choices = self._ai_file_state("_ai_file_choices", dict)
            record = pending.pop(check_key, None)
            asking.discard(check_key)
            choices[check_key] = choice or None
            if len(choices) > 200:
                for old_key in list(choices)[:-100]:
                    choices.pop(old_key, None)
        if record is None:
            _log("AI 单文件校验：找不到待处理的文件记录，忽略本次选择")
            return
        current_subject = str(
            record.get("target_subject")
            or record.get("schedule_subject") or "")
        target = str(record.get("target") or "")
        label = ("保持当前位置"
                 if keep or choice else "都不是，取消移动并放回桌面")
        _log("AI 单文件校验选择：%s -> %s" % (
            os.path.basename(str(record.get("path") or target)),
            choice or label))
        if keep or choice == current_subject:
            return
        if not choice:
            source = str(record.get("path") or "")
            if not target or not source:
                _log("AI 单文件校验：缺少归档或原位置记录，无法取消移动")
                return
            _log("AI 单文件校验：取消该文件的本次归档 %s → %s，"
                 "仅恢复该文件，不影响其他文件" % (current_subject, source))
            self._release_pending_source(source)
            self._spawn(self._undo_move, target, source, current_subject)
            return
        if not target or not os.path.isfile(target):
            _log("AI 单文件校验：归档文件已不存在，无法单独纠正 %s → %s"
                 % (current_subject, choice))
            return
        _log("AI 单文件校验：单独纠正该文件 %s → %s"
             % (current_subject, choice))
        self._spawn(
            self._relocate_ai_file, record, choice, current_subject)

    def _route_ai_file_suggestion(self, path, size, kind, origin,
                                  fallback_subject, fallback_reason, ask,
                                  allow_auto_move=True, keyword_subject="",
                                  force_ai=False):
        """Return True when an asynchronous AI suggestion owns the file."""
        if (not self.cfg.get("ai_enabled")
                or not self.cfg.get("ai_use_suggestions", True)):
            return False
        if keyword_subject and not force_ai:
            _log("AI 建议：跳过，文件名关键字已确定科目；文件=%s"
                 % os.path.basename(path))
            return False
        local_hint = fallback_subject or "无"
        if keyword_subject:
            _log("AI 建议：非上课时强制等待 AI 判断是否自动归档；"
                 "关键字优先科目=%s，文件=%s"
                 % (keyword_subject, os.path.basename(path)))
        else:
            _log("AI 建议：等待 AI 结果；本地候选=%s，文件=%s"
                 % (local_hint, os.path.basename(path)))
        self._spawn(
            self._request_ai_file_suggestion,
            path, size, kind, origin, fallback_subject,
            fallback_reason, ask, allow_auto_move, keyword_subject)
        return True

    def _request_ai_file_suggestion(self, path, size, kind, origin,
                                    fallback_subject, fallback_reason,
                                    ask, allow_auto_move=True,
                                    keyword_subject=""):
        name = os.path.basename(path)
        _log("AI 建议：开始请求 %s" % name)
        try:
            result = ai_suggest.AIClient(
                self.cfg.get("ai_url"), self.cfg.get("ai_model"),
                self.cfg.get("ai_api_key")).suggest(
                    os.path.basename(path), os.path.abspath(path),
                    config.subject_names(self.cfg))
        except Exception as exc:  # noqa: BLE001
            _log("AI 文件建议请求失败：%s（文件=%s）" % (exc, name))
            result = None
        if result:
            _log("AI 建议：返回科目=%s，把握程度=%d%%（文件=%s）"
                 % (result["subject"], round(result["confidence"]), name))
            _ask_threshold, auto_threshold = config.ai_confidence_thresholds(
                self.cfg)
            chosen_subject = keyword_subject or result["subject"]
            if (allow_auto_move
                    and self.cfg.get("ai_auto_move_non_lesson")
                    and result["confidence"] > auto_threshold):
                _log("AI 自动归档：非上课时把握度超过 %d%%，"
                     "目标科目=%s%s（文件=%s）"
                     % (auto_threshold, chosen_subject,
                        "（关键字优先）" if keyword_subject else "", name))
                self._move_file(
                    path, chosen_subject, origin, auto=True)
                return
            if keyword_subject:
                reason = ("文件名关键字优先 · AI 把握程度 %d%%"
                          % round(result["confidence"]))
            else:
                reason = "AI 建议 · 把握程度 %d%%" % round(
                    result["confidence"])
            self._show_file_bubble(
                path, size, chosen_subject, reason, origin, kind)
            _log("AI 建议：已显示建议科目=%s（文件=%s）"
                 % (chosen_subject, name))
            return
        if keyword_subject:
            _log("AI 建议：无有效结果，按关键字优先回退科目=%s（文件=%s）"
                 % (keyword_subject, name))
            self._show_file_bubble(
                path, size, keyword_subject,
                "文件名关键字优先 · AI 未返回有效结果",
                origin, kind)
            return
        if fallback_subject:
            _log("AI 建议：无有效结果，回退本地候选=%s（文件=%s）"
                 % (fallback_subject, name))
            self._show_file_bubble(
                path, size, fallback_subject, fallback_reason, origin, kind)
        elif ask:
            _log("AI 建议：无有效结果，改为手动选择科目（文件=%s）" % name)
            self._show_ask_bubble(path, size, origin, kind)
        else:
            _log("AI 建议：无有效结果，且没有本地分类（文件=%s）" % name)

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
            previous = self._lesson_shortcut_subject or ""
            same_subject = bool(
                getattr(self, "_lesson_shortcut_initialized", False) and subject
                and subject == previous)
            if subject:
                self.lesson_shortcuts.refresh(
                    subject,
                    self.cfg.get("lesson_shortcut_count", 5),
                    bool(self.cfg.get("lesson_sort_shortcuts")),
                    preserve_extra=bool(
                        same_subject
                        and self.cfg.get("lesson_auto_extra_shortcuts")))
                if getattr(
                        self.lesson_shortcuts,
                        "last_refresh_incomplete", False):
                    self._lesson_shortcut_refresh.set()
            else:
                self.lesson_shortcuts.clear()
            self._lesson_shortcut_subject = subject or None
            self._lesson_shortcut_initialized = True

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
            previous = getattr(
                self, "_lesson_shortcut_subject", None) or ""
            same_subject = bool(
                getattr(self, "_lesson_shortcut_initialized", False)
                and subject == previous)
            if (record.get("auto")
                    and info.get("segment") == "class"
                    and self.cfg.get("lesson_auto_extra_shortcuts")):
                if not same_subject:
                    # add_extra appends to the live set. Establish the new
                    # lesson's baseline first; otherwise links from a
                    # previous lesson (or an empty startup state) remain the
                    # only known state when the polling worker wakes up.
                    self.lesson_shortcuts.refresh(
                        subject, self.cfg.get("lesson_shortcut_count", 5),
                        sort_by_modified, preserve_extra=False)
                link = self.lesson_shortcuts.add_extra(
                    subject, record["target"], sort_by_modified,
                    self.cfg.get("lesson_shortcut_count", 5))
                ready = bool(link)
            else:
                links = self.lesson_shortcuts.refresh(
                    subject, self.cfg.get("lesson_shortcut_count", 5),
                    sort_by_modified,
                    preserve_extra=bool(
                        same_subject
                        and self.cfg.get("lesson_auto_extra_shortcuts")))
                ready = bool(links)
            if getattr(self.lesson_shortcuts, "last_refresh_incomplete", False):
                self._lesson_shortcut_refresh.set()
            self._lesson_shortcut_subject = subject or None
            self._lesson_shortcut_initialized = True
            return ready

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
        if record.get("delete_after"):
            delay = max(0.2, float(record["delete_after"]) - time.monotonic())
            timer = threading.Timer(delay, self._unlock_event.set)
            timer.daemon = True
            timer.start()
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

    def _release_pending_source(self, src):
        source_key = os.path.normcase(os.path.abspath(src))
        with self._pending_unlock_lock:
            matched = next(
                (record for record in self._pending_unlock
                 if os.path.normcase(os.path.abspath(record["src"]))
                 == source_key), None)
            if matched:
                self._pending_unlock.remove(matched)
        if matched and os.path.exists(src):
            winapi.set_file_hidden(src, False)

    def _retry_pending_move(self, record):
        if time.monotonic() < float(record.get("delete_after") or 0):
            return False
        expected = record.get("signatures")
        if record.get("completion_done") and expected:
            if fileops.file_signature(record["src"]) != expected[0]:
                self._abandon_pending_source(record, redetect=True)
                return True
        status = fileops.remove_verified_source(
            record["src"], record["target"], expected_signatures=expected)
        if status == "changed":
            if record.get("completion_done"):
                self._abandon_pending_source(record, redetect=True)
                return True
            fileops.copy_replace_verified(
                record["src"], record["target"])
            record["signatures"] = (
                fileops.file_signature(record["src"]),
                fileops.file_signature(record["target"]))
            status = fileops.remove_verified_source(
                record["src"], record["target"],
                expected_signatures=record["signatures"])
        if status not in ("removed", "missing"):
            now = time.monotonic()
            if now - float(record.get("last_busy_log") or 0) >= 30:
                record["last_busy_log"] = now
                _log("源文件仍无法删除（%s）：%s"
                     % (status, record["src"]))
            return False
        self._remove_pending_move(record)
        if record.get("completion_done"):
            self._finish_pending_cleanup(record)
        else:
            self._finish_archive(record)
        return True

    def _abandon_pending_source(self, record, redetect=False):
        self._remove_pending_move(record)
        src = record["src"]
        if record.get("hidden") and os.path.exists(src):
            winapi.set_file_hidden(src, False)
        _log("源文件已变化或不可安全删除，已停止旧清理任务：%s" % src)
        if redetect and os.path.isfile(src):
            try:
                st = os.stat(src)
                self._recent.pop(src, None)
                self._on_new_file(
                    src, st.st_size, st.st_mtime, record.get("origin") or "桌面")
            except OSError:
                pass

    def _finish_pending_cleanup(self, record):
        if self.watcher:
            self.watcher.rescan()
        if self.dl_watcher:
            self.dl_watcher.rescan()
        self._ui(self.refresh_main)
        _log("延迟删除完成：%s" % record["src"])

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
            "文件已移入对应科目文件夹，但您仍然可在「%s」课时"
            "通过桌面快捷方式打开" % subject,
        ]
        spec = {
            "title": "归档完成",
            "body": body,
            "hint": "文件：%s" % config.short_name(
                os.path.basename(target), 42),
            "buttons": [
                {"id": "open", "text": "打开文件", "kind": "ghost"},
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
                self.open_file(target)
            elif aid == "cancel_archive":
                win.begin_close()
                self._release_pending_source(src)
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
        target_dir = config.subject_path(self.cfg, subject)
        if (auto
                and self.cfg.get("prevent_auto_create_subject_folders")
                and not os.path.isdir(target_dir)):
            _log("自动归档跳过：科目「%s」文件夹不存在（%s）"
                 % (subject, target_dir))
            return "missing-folder"
        target = os.path.join(target_dir, os.path.basename(src))
        os.makedirs(target_dir, exist_ok=True)
        if winapi.is_admin():
            winapi.grant_current_user_access(target_dir, recursive=True)
        try:
            fileops.copy_replace_verified(src, target)
        except PermissionError:
            winapi.grant_current_user_access(target_dir, recursive=True)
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
        record["signatures"] = (
            fileops.file_signature(src),
            fileops.file_signature(target))
        record["link_ready"] = self._prepare_link_after_copy(record)
        if record["hidden"]:
            if not fileops.files_match(src, target):
                fileops.copy_replace_verified(src, target)
                record["signatures"] = (
                    fileops.file_signature(src),
                    fileops.file_signature(target))
            if not winapi.set_file_hidden(src, True):
                raise OSError("无法隐藏原文件")
            record["delete_after"] = (
                time.monotonic() + HIDE_DELETE_DELAY_SECONDS)
            record["completion_done"] = True
            self._enqueue_pending_move(record)
            try:
                self._finish_archive(record)
            except Exception:
                _log("隐藏文件后显示归档完成失败：\n%s"
                     % traceback.format_exc())
            return "hidden"
        status = fileops.remove_verified_source(
            src, target, expected_signatures=record["signatures"])
        if status == "changed":
            fileops.copy_replace_verified(src, target)
            record["signatures"] = (
                fileops.file_signature(src),
                fileops.file_signature(target))
            status = fileops.remove_verified_source(
                src, target, expected_signatures=record["signatures"])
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
            return None
        try:
            if os.path.exists(src):
                # The delayed-delete path may still have the hidden original.
                # In that case cancellation only removes the copied archive.
                fileops.remove_file(target)
                returned = src
            else:
                source_dir = os.path.dirname(src)
                os.makedirs(source_dir, exist_ok=True)
                returned = self._unique_target(
                    source_dir, os.path.basename(target))
                fileops.copy_replace_verified(target, returned)
                status = fileops.remove_verified_source(target, returned)
                if status not in ("removed", "missing"):
                    try:
                        fileops.remove_file(returned)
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
            return None
        try:
            status = self._stage_move(src, subject, origin, auto, notify=True)
        except Exception as e:  # noqa: BLE001
            _log("安全移动失败：%r" % (e,))
            self._show_move_error(src, subject, e)
            return None
        if status == "hidden":
            _log("归档完成，后台清理隐藏原文件：%s" % src)
        else:
            _log("安全移动状态：%s（%s）" % (status, src))
        return status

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
                if status in ("done", "hidden"):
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
