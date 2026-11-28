# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Verified copy and deferred source deletion helpers."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import time

from . import winapi


_COPY_LOCKS = {}
_COPY_LOCKS_GUARD = threading.Lock()
_TEMP_RE = re.compile(
    r"^(?:\..+\.[0-9a-f]{32}\.tmp|\.dsr-copy-[0-9a-f]{16}\.tmp)$",
    re.IGNORECASE)


def file_signature(path):
    """Return a cheap identity/version tuple for an existing file."""
    try:
        stat = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return (
        int(stat.st_size),
        int(stat.st_mtime_ns),
        int(getattr(stat, "st_ino", 0) or 0),
        int(getattr(stat, "st_dev", 0) or 0),
    )


def _copy_lock(target):
    key = os.path.normcase(os.path.abspath(target))
    with _COPY_LOCKS_GUARD:
        return _COPY_LOCKS.setdefault(key, threading.RLock())


def _temp_path(target):
    name = hashlib.sha1(
        os.path.normcase(os.path.abspath(target)).encode("utf-8")
    ).hexdigest()[:16]
    return os.path.join(os.path.dirname(target), ".dsr-copy-%s.tmp" % name)


def _remove_temp(path, attempts=3):
    for attempt in range(max(1, int(attempts))):
        try:
            winapi.set_file_readonly(path, False)
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt + 1 < attempts:
                time.sleep(0.05 * (attempt + 1))
    return not os.path.exists(path)


def _deferred_temp_cleanup(path, attempt=0):
    if not os.path.exists(path):
        return
    if _remove_temp(path, attempts=1):
        return
    if attempt >= 4:
        return
    timer = threading.Timer(
        min(10.0, 0.5 * (2 ** attempt)),
        _deferred_temp_cleanup, args=(path, attempt + 1))
    timer.daemon = True
    timer.start()


def cleanup_copy_temps(directory, target=None):
    """Remove only the application's own interrupted-copy files."""
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return 0
    target_name = os.path.basename(target) if target else None
    legacy_prefix = (
        ".%s." % target_name if target_name else None)
    removed = 0
    for entry in entries:
        try:
            matches = bool(
                target is not None
                and os.path.normcase(os.path.abspath(entry.path))
                == os.path.normcase(os.path.abspath(_temp_path(target))))
            if legacy_prefix:
                matches = matches or (
                    entry.name.startswith(legacy_prefix)
                    and entry.name.endswith(".tmp")
                    and len(entry.name) == len(legacy_prefix) + 36)
            if target is None:
                matches = bool(_TEMP_RE.match(entry.name))
            if (matches and entry.is_file(follow_symlinks=False)
                    and _remove_temp(entry.path, attempts=2)):
                removed += 1
        except OSError:
            continue
    return removed


def copy_replace_verified(src, target, attempts=3):
    """Copy to a verified temporary file, then atomically replace target."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temp = _temp_path(target)
    last_error = None
    with _copy_lock(target):
        cleanup_copy_temps(os.path.dirname(target), target)
        for attempt in range(max(1, int(attempts))):
            _remove_temp(temp, attempts=2)
            try:
                shutil.copy2(src, temp)
                if not files_match(src, temp):
                    raise OSError("复制后的文件校验不一致")
                winapi.set_file_readonly(target, False)
                os.replace(temp, target)
                return target
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if not _remove_temp(temp):
                    _deferred_temp_cleanup(temp)
                if attempt + 1 < attempts:
                    continue
    raise OSError("复制或校验失败：%s" % last_error)


def files_match(first, second):
    """Return True only when size and SHA-256 digest are identical."""
    try:
        if os.path.getsize(first) != os.path.getsize(second):
            return False
        return file_digest(first) == file_digest(second)
    except OSError:
        return False


def file_digest(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.digest()


def remove_file(path):
    """Delete one application-managed file after clearing its readonly bit."""
    winapi.set_file_readonly(path, False)
    os.remove(path)


def remove_verified_source(src, target, expected_signatures=None):
    """Delete src only after target still matches it.

    Returns ``removed``, ``missing`` or ``busy``. Callers keep ``busy`` items
    pending and retry when the application receives another state change.
    """
    if not os.path.exists(src):
        return "missing"
    if expected_signatures is None:
        if not files_match(src, target):
            return "changed"
    else:
        source_signature, target_signature = expected_signatures
        if (file_signature(src) != source_signature
                or file_signature(target) != target_signature):
            # A previous verified copy makes re-reading large files on every
            # retry unnecessary, but metadata changes must fall back to a
            # full content check before deleting anything.
            if not files_match(src, target):
                return "changed"
    try:
        remove_file(src)
        return "removed"
    except PermissionError:
        return "busy"
    except OSError:
        return "busy"
