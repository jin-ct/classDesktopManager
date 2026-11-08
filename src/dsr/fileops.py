# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Verified copy and deferred source deletion helpers."""
from __future__ import annotations

import hashlib
import os
import shutil
import uuid


def copy_replace_verified(src, target, attempts=3):
    """Copy to a verified temporary file, then atomically replace target."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    last_error = None
    for attempt in range(max(1, int(attempts))):
        temp = os.path.join(
            os.path.dirname(target),
            ".%s.%s.tmp" % (os.path.basename(target), uuid.uuid4().hex))
        try:
            shutil.copy2(src, temp)
            if not files_match(src, temp):
                raise OSError("复制后的文件校验不一致")
            os.replace(temp, target)
            return target
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            try:
                if os.path.isfile(temp):
                    os.remove(temp)
            except OSError:
                pass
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


def remove_verified_source(src, target):
    """Delete src only after target still matches it.

    Returns ``removed``, ``missing`` or ``busy``. Callers keep ``busy`` items
    pending and retry when the application receives another state change.
    """
    if not os.path.exists(src):
        return "missing"
    if not files_match(src, target):
        return "changed"
    try:
        os.remove(src)
        return "removed"
    except PermissionError:
        return "busy"
    except OSError:
        return "busy"
