# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""ClassIsland 课程联动：IPC 直连与原插件快照兼容层。

ClassIsland 插件（classisland-plugin）会在上课状态变化时，把当前课程写到
``%APPDATA%\\classDesktopManager\\classisland.json``，每 10 秒刷新一次心跳。
开启 ``classisland_ipc`` 时优先使用内置 helper 的官方 IPC 状态；IPC 暂不可用
则自动回退到原插件快照。任何异常都退化为「没有课程信息」，不影响归档主流程。
"""
from __future__ import annotations

import json
import os
import time

from . import paths

SNAPSHOT_NAME = "classisland.json"
SCHEMA = 1
DEFAULT_MAX_AGE = 60  # 秒；超过这个时间没更新就当作 ClassIsland 已退出


def snapshot_path():
    return os.path.join(paths.appdata_dir(), SNAPSHOT_NAME)


def read_raw(max_age=DEFAULT_MAX_AGE):
    """读取原插件快照；文件缺失、损坏或过期时返回 None。"""
    path = snapshot_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return None
    try:
        updated = float(data.get("updated") or 0)
    except (TypeError, ValueError):
        return None
    if updated <= 0 or time.time() - updated / 1000.0 > max_age:
        return None
    return data


def current(max_age=DEFAULT_MAX_AGE, cfg=None, ipc=None):
    """当前正在上的课。

    返回 ``{"subject": "数学", "state": "OnClass", "next": "语文"}``；
    不在上课、没有科目或快照过期时返回 None。
    """
    data, source = _select_raw(max_age, cfg, ipc)
    if not data:
        return None
    subject = str(data.get("subject") or "").strip()
    if not subject or not data.get("onClass"):
        return None
    return {
        "subject": subject,
        "state": str(data.get("state") or ""),
        "next": str(data.get("nextSubject") or "").strip(),
        "start": str(data.get("start") or ""),
        "end": str(data.get("end") or ""),
        "timeType": data.get("timeType"),
        "trigger": str(data.get("trigger") or ""),
        "source": source,
    }


def describe(max_age=DEFAULT_MAX_AGE, cfg=None, ipc=None):
    """给设置界面用的一行状态说明。"""
    use_ipc = bool(isinstance(cfg, dict) and cfg.get("classisland_ipc"))
    if use_ipc:
        live = ipc.raw(max_age) if ipc is not None else None
        if live:
            return _describe_data(live, "IPC · ")
        legacy = read_raw(max_age)
        if legacy:
            return _describe_data(legacy, "IPC 未连接，使用插件快照 · ")
        if ipc is None:
            return "IPC 未启动（保存设置后会启动 helper）"
        return "IPC · %s" % ipc.status_text()

    data = read_raw(max_age)
    return _describe_data(data, "")


def _select_raw(max_age, cfg, ipc):
    if isinstance(cfg, dict) and cfg.get("classisland_ipc"):
        live = ipc.raw(max_age) if ipc is not None else None
        if live:
            return live, "ipc"
        legacy = read_raw(max_age)
        if legacy:
            return legacy, "plugin"
        return None, "ipc"
    return read_raw(max_age), "plugin"


def _describe_data(data, prefix=""):
    if not data:
        if prefix:
            return prefix + "未连接 ClassIsland"
        if os.path.exists(snapshot_path()):
            return "快照已过期（ClassIsland 可能没在运行）"
        return "未连接：请先安装并启动 ClassIsland 与配套插件"
    subject = str(data.get("subject") or "").strip()
    state = str(data.get("state") or "")
    start = str(data.get("start") or "").strip()
    end = str(data.get("end") or "").strip()
    period = ("，%s–%s" % (start or "?", end or "?")) if (start or end) else ""
    if data.get("onClass") and subject:
        return "%s当前课程：%s（%s%s）" % (
            prefix, subject, state or "OnClass", period)
    if subject:
        return "%s当前不是上课时间（%s，最近科目 %s%s）" % (
            prefix, state or "未知", subject, period)
    return "%s已连接 ClassIsland（%s，暂无课程）" % (
        prefix, state or "无状态")
