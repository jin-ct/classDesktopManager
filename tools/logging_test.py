# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Verify the application uses bounded rotating logs in the logs folder."""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from dsr import logging_setup, paths  # noqa: E402

ok = True


def check(name, condition, extra=""):
    global ok
    ok = ok and bool(condition)
    print("%-4s %s %s" % ("PASS" if condition else "FAIL", name, extra),
          flush=True)


def main():
    old_appdata = os.environ.get("APPDATA")
    try:
        with tempfile.TemporaryDirectory(prefix="dsr_logs_") as temp:
            os.environ["APPDATA"] = temp
            expected_dir = os.path.join(temp, "classDesktopManager", "logs")
            check("日志位于 logs 文件夹",
                  os.path.dirname(paths.log_path()) == expected_dir,
                  paths.log_path())

            logging_setup.configure(max_bytes=1024, backup_count=3)
            for index in range(40):
                logging_setup.write(
                    "log record %03d %s" % (index, "x" * 120))
            logging_setup.shutdown()

            files = sorted(pathlib.Path(expected_dir).glob("app.log*"))
            names = [item.name for item in files]
            check("滚动日志目录已自动创建", os.path.isdir(expected_dir),
                  expected_dir)
            check("保留当前日志和 3 份旧日志",
                  names == ["app.log", "app.log.1", "app.log.2", "app.log.3"],
                  names)
            current = pathlib.Path(expected_dir, "app.log").read_text(
                encoding="utf-8")
            check("当前日志包含最新记录", "log record 039" in current)
    finally:
        logging_setup.shutdown()
        if old_appdata is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = old_appdata

    print("\n结果：", "全部通过" if ok else "有失败项")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
