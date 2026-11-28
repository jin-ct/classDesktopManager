# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Application-wide rotating file logging."""
from __future__ import annotations

import logging
import os
import threading
from logging.handlers import RotatingFileHandler

from . import paths

LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 5

_logger = logging.getLogger("classDesktopManager")
_configure_lock = threading.RLock()
_configured_path = None


def configure(log_path=None, max_bytes=LOG_MAX_BYTES,
              backup_count=LOG_BACKUP_COUNT):
    """Configure one shared rotating handler and return the active log path."""
    global _configured_path

    path = os.path.abspath(log_path or paths.log_path())
    with _configure_lock:
        if (_configured_path == path
                and any(isinstance(handler, RotatingFileHandler)
                        for handler in _logger.handlers)):
            return path

        os.makedirs(os.path.dirname(path), exist_ok=True)
        for handler in list(_logger.handlers):
            _logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass

        handler = RotatingFileHandler(
            path,
            mode="a",
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
            delay=False,
        )
        handler.setFormatter(logging.Formatter(
            "[%(asctime)s] [%(levelname)s] [%(threadName)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ))
        _logger.addHandler(handler)
        _logger.setLevel(logging.INFO)
        _logger.propagate = False
        _configured_path = path
        return path


def write(message, level="INFO"):
    """Write a message without allowing logging failures to affect the app."""
    try:
        if _configured_path is None:
            configure()
        level_number = getattr(
            logging, str(level or "INFO").upper(), logging.INFO)
        _logger.log(level_number, str(message))
    except Exception:
        pass


def shutdown():
    """Flush and close the shared log handler."""
    global _configured_path

    with _configure_lock:
        for handler in list(_logger.handlers):
            _logger.removeHandler(handler)
            try:
                handler.flush()
                handler.close()
            except Exception:
                pass
        _configured_path = None
