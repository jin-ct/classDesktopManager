# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Temporary desktop shortcuts for files in the active lesson folder."""
from __future__ import annotations

import json
import os
import subprocess
import threading

from . import desktopview, paths, winapi

MAX_SHORTCUTS = 50
_POWERSHELL = r"""
$ErrorActionPreference = 'Stop'
$items = ConvertFrom-Json -InputObject $env:DSR_LESSON_SHORTCUTS
$shell = New-Object -ComObject WScript.Shell
foreach ($item in @($items)) {
    $shortcut = $shell.CreateShortcut([string]$item.link)
    $shortcut.TargetPath = [string]$item.target
    $shortcut.WorkingDirectory = [string]$item.workdir
    $shortcut.Save()
}
"""


def clamp_count(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 5
    return max(1, min(MAX_SHORTCUTS, number))


class LessonShortcutManager:
    """Owns only the .lnk files it created and can remove them exactly."""

    def __init__(self, desktop, manifest_path=None, log_fn=None,
                 runner=None, use_symlinks=False, symlinker=None):
        self.desktop = os.path.abspath(desktop)
        self.manifest_path = manifest_path or paths.lesson_shortcuts_path()
        self._log = log_fn or (lambda _message: None)
        self._runner = runner or self._run_powershell
        self._symlinker = symlinker or os.symlink
        self.use_symlinks = bool(use_symlinks)
        self._lock = threading.RLock()
        self._created = []

    def clear_stale(self):
        """Remove shortcuts left by a previous process."""
        with self._lock:
            self._created = self._read_manifest()
            had_links = bool(self._created)
            self._clear_locked()
            if had_links:
                winapi.refresh_desktop()

    def clear(self):
        with self._lock:
            had_links = bool(self._created)
            self._clear_locked()
            if had_links:
                winapi.refresh_desktop()

    def refresh(self, subject, limit=5, sort_by_modified=False):
        """Replace the current lesson's shortcuts with the newest N files."""
        with self._lock:
            had_links = bool(self._created)
            self._clear_locked()
            folder = os.path.join(self.desktop, str(subject or "").strip())
            if not subject or not os.path.isdir(folder):
                if had_links:
                    winapi.refresh_desktop()
                return []
            files = []
            try:
                for name in os.listdir(folder):
                    full = os.path.join(folder, name)
                    if not os.path.isfile(full) or name.lower().endswith(".lnk"):
                        continue
                    try:
                        mtime = os.stat(full).st_mtime_ns
                    except OSError:
                        continue
                    files.append((mtime, name, full))
            except OSError as exc:
                self._log("读取课时快捷方式目录失败：%r" % (exc,))
                return []

            files.sort(key=lambda item: (-item[0], item[1].lower()))
            selected = files[:clamp_count(limit)]
            if sort_by_modified:
                # Oldest first and newest last, matching the original files'
                # ascending modification-date order.
                selected = list(reversed(selected))
            items = []
            reserved = set()
            for mtime, name, target in selected:
                link = self._link_path(subject, name, reserved)
                reserved.add(os.path.normcase(link))
                items.append({
                    "link": link,
                    "target": target,
                    "workdir": folder,
                    "mtime_ns": mtime,
                    "link_type": "symlink" if self.use_symlinks
                    else "shortcut",
                })
            if not items:
                if had_links:
                    winapi.refresh_desktop()
                return []
            try:
                if self.use_symlinks:
                    self._create_symlinks(items)
                else:
                    self._runner(items)
            except Exception as exc:  # noqa: BLE001
                self._log("创建课时快捷方式失败：%r" % (exc,))
                self._created = [item for item in items
                                 if os.path.isfile(item["link"])]
                self._save_manifest()
                winapi.refresh_desktop()
                return list(self._created)

            self._created = [item for item in items
                             if os.path.isfile(item["link"])]
            if sort_by_modified:
                self._match_shortcut_times()
            self._save_manifest()
            winapi.refresh_desktop()
            if sort_by_modified:
                if not desktopview.sort_desktop_by_modified(ascending=True):
                    self._log("无法通过 Shell 视图设置桌面修改日期排序")
            return list(self._created)

    def _match_shortcut_times(self):
        """Give each .lnk its original file's modified time for shell sorting."""
        for item in self._created:
            try:
                stat = os.stat(item["target"])
                os.utime(item["link"],
                         ns=(stat.st_atime_ns, stat.st_mtime_ns),
                         follow_symlinks=False)
            except Exception as exc:
                self._log("设置快捷方式时间失败：%s（%r）"
                          % (item.get("link"), exc))

    def _link_path(self, subject, filename, reserved):
        stem = filename
        budget = max(24, min(180, 240 - len(self.desktop) - 1))
        if len(stem) > budget:
            keep = budget - 1
            stem = stem[:keep] + "…"
        base = stem if self.use_symlinks else stem + ".lnk"
        candidate = os.path.join(self.desktop, base)
        index = 2
        while (os.path.lexists(candidate)
               or os.path.normcase(candidate) in reserved):
            if self.use_symlinks:
                root, ext = os.path.splitext(stem)
                suffix = " (%d)%s" % (index, ext)
                name = root
            else:
                suffix = " (%d).lnk" % index
                name = stem
            candidate = os.path.join(
                self.desktop, name[:max(1, 235 - len(suffix) - len(
                    self.desktop))] + suffix)
            index += 1
        return candidate

    def _owned_link(self, link, link_type=None):
        try:
            parent = os.path.dirname(os.path.abspath(link))
            if parent != self.desktop:
                return False
            if link_type == "symlink":
                return os.path.islink(link)
            return str(link).lower().endswith(".lnk")
        except Exception:
            return False

    def _clear_locked(self):
        for item in self._created:
            link = str(item.get("link") or "")
            if not self._owned_link(link, item.get("link_type")):
                continue
            try:
                if os.path.isfile(link):
                    os.remove(link)
            except OSError as exc:
                self._log("删除课时快捷方式失败：%s（%r）" % (link, exc))
        self._created = []
        self._save_manifest()

    def _read_manifest(self):
        try:
            with open(self.manifest_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, list):
                return []
            return [item for item in data if isinstance(item, dict)]
        except Exception:
            return []

    def _save_manifest(self):
        tmp = self.manifest_path + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.manifest_path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self._created, handle, ensure_ascii=False, indent=1)
            os.replace(tmp, self.manifest_path)
        except Exception as exc:  # noqa: BLE001
            self._log("保存课时快捷方式清单失败：%r" % (exc,))

    def _create_symlinks(self, items):
        for item in items:
            self._symlinker(item["target"], item["link"],
                            target_is_directory=False)

    @staticmethod
    def _run_powershell(items):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # Keep each environment block well below the Windows size limit,
        # even when the desktop path is very long.
        for offset in range(0, len(items), 8):
            env = dict(os.environ)
            env["DSR_LESSON_SHORTCUTS"] = json.dumps(
                items[offset:offset + 8], ensure_ascii=False)
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive",
                 "-WindowStyle", "Hidden", "-Command", _POWERSHELL],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                creationflags=flags,
                env=env,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                raise RuntimeError(
                    detail[:300] or "PowerShell 创建快捷方式失败")
