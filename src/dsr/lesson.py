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
from datetime import datetime

from . import paths

SNAPSHOT_NAME = "classisland.json"
SCHEMA = 1
DEFAULT_MAX_AGE = 60  # 秒；超过这个时间没更新就当作 ClassIsland 已退出
AFTER_SCHOOL_GRACE = 5 * 60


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
    """当前有效的归档科目。

    除正在上的课之外，课间前半段沿用上一节，后半段切换到下一节；
    放学后的前 5 分钟仍沿用最后一节。返回::

        {"subject": "数学", "state": "OnClass", "next": "语文", ...}

    不在有效时段、没有科目或快照过期时返回 None。
    """
    data, source = _select_raw(max_age, cfg, ipc)
    if not data:
        return None
    return effective(data, source=source)


def effective(data, source=None, now=None):
    """把原始 ClassIsland 状态映射为当前应使用的科目和时段。"""
    if not isinstance(data, dict):
        return None
    subject = str(data.get("subject") or "").strip()
    state = str(data.get("state") or "")
    state_key = state.lower().replace("_", "").replace(" ", "")
    next_subject = str(data.get("nextSubject") or "").strip()
    last_subject = str(data.get("lastSubject") or "").strip()
    start = str(data.get("start") or "").strip()
    end = str(data.get("end") or "").strip()
    now_seconds = _local_seconds(now)
    effective_subject = None
    segment = ""

    if data.get("onClass"):
        effective_subject = subject
        segment = "class"
    elif "break" in state_key:
        start_s = _clock_seconds(start)
        end_s = _clock_seconds(end)
        if start_s is not None and end_s is not None and end_s >= start_s:
            midpoint = (start_s + end_s) / 2.0
            if now_seconds < midpoint:
                effective_subject = last_subject or subject
                segment = "break_previous"
            else:
                effective_subject = next_subject
                segment = "break_next"
    elif "afterschool" in state_key:
        last_end = _clock_seconds(str(data.get("lastEnd") or "").strip())
        if last_end is not None and now_seconds <= last_end + AFTER_SCHOOL_GRACE:
            effective_subject = last_subject or subject
            segment = "after_school"

    if not effective_subject:
        return None
    period_start = start
    period_end = end
    if segment == "break_previous":
        period_start = str(data.get("lastStart") or start)
        period_end = str(data.get("lastEnd") or "")
    elif segment in ("break_next", "after_school"):
        period_start = start if segment == "break_next" else str(
            data.get("lastStart") or "")
        period_end = end if segment == "break_next" else str(
            data.get("lastEnd") or "")
    return {
        "subject": effective_subject,
        "state": state,
        "next": next_subject,
        "start": period_start,
        "end": period_end,
        "timeType": data.get("timeType"),
        "trigger": str(data.get("trigger") or ""),
        "source": source,
        "segment": segment,
        "last": last_subject,
        "window": _window_key(effective_subject, segment, period_start,
                              period_end),
    }


def _local_seconds(now=None):
    dt = datetime.fromtimestamp(time.time() if now is None else float(now))
    return dt.hour * 3600 + dt.minute * 60 + dt.second


def _clock_seconds(value):
    """解析 ClassIsland 的 HH:mm:ss；也兼容 HH:mm。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parts = [int(part) for part in text.split(":")]
        if len(parts) == 2:
            parts.append(0)
        if len(parts) != 3:
            return None
        h, m, s = parts
        if not (0 <= h <= 24 and 0 <= m < 60 and 0 <= s < 60):
            return None
        return h * 3600 + m * 60 + s
    except (TypeError, ValueError):
        return None


def _window_key(subject, segment, start, end):
    return "%s|%s|%s|%s" % (subject or "", segment or "", start or "", end or "")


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
    active = effective(data, source=prefix)
    if active and active.get("segment") == "break_previous":
        return "%s课间前半段：沿用「%s」%s" % (
            prefix, active["subject"], period)
    if active and active.get("segment") == "break_next":
        return "%s课间后半段：准备「%s」%s" % (
            prefix, active["subject"], period)
    if active and active.get("segment") == "after_school":
        return "%s放学后 5 分钟内：沿用「%s」" % (
            prefix, active["subject"])
    if data.get("onClass") and subject:
        return "%s当前课程：%s（%s%s）" % (
            prefix, subject, state or "OnClass", period)
    if subject:
        return "%s当前不是上课时间（%s，最近科目 %s%s）" % (
            prefix, state or "未知", subject, period)
    return "%s已连接 ClassIsland（%s，暂无课程）" % (
        prefix, state or "无状态")
