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

    正在上的课直接使用当前科目；上一节结束后和下一节开始前的可调窗口内，
    分别沿用上一节或使用下一节。返回::

        {"subject": "数学", "state": "OnClass", "next": "语文", ...}

    不在有效时段、没有科目或快照过期时返回 None。
    """
    data, source = _select_raw(max_age, cfg, ipc)
    if not data:
        return None
    grace = _configured_grace(cfg)
    return effective(data, source=source, grace_minutes=grace)


def effective(data, source=None, now=None, grace_minutes=5):
    """把原始 ClassIsland 状态映射为当前应使用的科目和时段。"""
    if not isinstance(data, dict):
        return None
    subject = str(data.get("subject") or "").strip()
    state = str(data.get("state") or "")
    state_key = state.lower().replace("_", "").replace(" ", "")
    next_subject = str(data.get("nextSubject") or "").strip()
    next_start = str(data.get("nextStart") or "").strip()
    last_subject = str(data.get("lastSubject") or "").strip()
    start = str(data.get("start") or "").strip()
    end = str(data.get("end") or "").strip()
    next_end = str(data.get("nextEnd") or "").strip()
    now_value = time.time() if now is None else float(now)
    now_dt = datetime.fromtimestamp(now_value)
    now_seconds = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second
    date_key = now_dt.strftime("%Y-%m-%d")
    effective_subject = None
    segment = ""

    if data.get("onClass") and subject:
        effective_subject = subject
        segment = "class"
    else:
        next_begin = _clock_seconds(next_start)
        grace = _grace_seconds(grace_minutes)
        if (next_subject and next_begin is not None
                and next_begin - grace <= now_seconds <= next_begin):
            # The first lesson of a morning/afternoon session may not have a
            # dedicated preparation state. Use the next-class timetable item
            # itself, as documented by CurrentTimeLayoutItem /
            # NextClassTimeLayoutItem.
            effective_subject = next_subject
            segment = "pre_class"

    if not effective_subject and state_key in ("onclass", "prepareonclass"):
        start_s = _clock_seconds(start)
        end_s = _clock_seconds(end)
        grace = _grace_seconds(grace_minutes)
        if (state_key == "onclass" and subject
                and _within_period(now_seconds, start_s, end_s)):
            # The helper's onClass flag additionally requires the timer to be
            # running. There is a short gap after entering OnClass and before
            # the timer starts (and another one while it is paused). The
            # timetable item itself is still authoritative during its
            # scheduled interval, otherwise shortcuts are cleared on entry
            # and created again a moment later.
            effective_subject = subject
            segment = "class"
        elif (start_s is not None and now_seconds < start_s
                and start_s - now_seconds <= grace):
            # PrepareOnClass can already select the upcoming item, and the
            # legacy plugin also reports OnClass briefly before its timer
            # starts.
            effective_subject = subject
            segment = "pre_class"
    elif not effective_subject and "break" in state_key:
        grace = _grace_seconds(grace_minutes)
        last_end = _clock_seconds(
            str(data.get("lastEnd") or "").strip())
        next_begin = _clock_seconds(next_start or end)
        if (next_begin is not None
                and now_seconds >= next_begin - grace):
            effective_subject = next_subject
            segment = "pre_class"
        elif (last_end is not None
                and now_seconds <= last_end + grace):
            effective_subject = last_subject or subject
            segment = "pre_recess"
    elif not effective_subject and "afterschool" in state_key:
        last_end = _clock_seconds(str(data.get("lastEnd") or "").strip())
        if (last_end is not None
                and now_seconds <= last_end
                + _grace_seconds(grace_minutes)):
            effective_subject = last_subject or subject
            segment = "after_school"

    if not effective_subject:
        return None
    period_start = start
    period_end = end
    if segment == "pre_recess":
        period_start = str(data.get("lastStart") or start)
        period_end = str(data.get("lastEnd") or "")
    elif segment in ("pre_class", "after_school"):
        if segment == "pre_class":
            # During a break / an ordinary timetable item the upcoming
            # lesson's own start and end live in nextStart / nextEnd. Using
            # the current item's end made the preparation window a different
            # lesson identity from the class that followed it.
            period_start = next_start or start
            period_end = next_end or end
        else:
            period_start = str(data.get("lastStart") or "")
            period_end = str(data.get("lastEnd") or "")
    return {
        "subject": effective_subject,
        "state": state,
        "next": next_subject,
        "nextStart": next_start,
        "nextEnd": next_end,
        "start": period_start,
        "end": period_end,
        "timeType": data.get("timeType"),
        "trigger": str(data.get("trigger") or ""),
        "source": source,
        "segment": segment,
        "last": last_subject,
        "window": _window_key(date_key, period_start, period_end),
    }


def _within_period(now_seconds, start_seconds, end_seconds):
    """Return True when ``now`` is inside a possibly overnight item."""
    if start_seconds is None or end_seconds is None:
        return False
    if start_seconds <= end_seconds:
        return start_seconds <= now_seconds <= end_seconds
    return now_seconds >= start_seconds or now_seconds <= end_seconds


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


def _grace_seconds(minutes):
    try:
        value = int(minutes)
    except (TypeError, ValueError):
        value = 5
    return max(0, min(30, value)) * 60


def _configured_grace(cfg):
    if not isinstance(cfg, dict):
        return 5
    try:
        return max(0, min(30, int(
            cfg.get("lesson_period_grace_minutes", 5))))
    except (TypeError, ValueError):
        return 5


def _window_key(date_key, start, end):
    """Identify one timetable slot across its pre-class/class/post windows.

    Segment and subject are deliberately excluded. ClassIsland can switch
    between PrepareOnClass, a break and OnClass for the same timetable slot,
    and an AI decision must survive those presentation-state changes. The
    local date is included so yesterday's same timetable period is not
    mistaken for today's already validated lesson.
    """
    return "%s|%s|%s" % (date_key or "", start or "", end or "")


def describe(max_age=DEFAULT_MAX_AGE, cfg=None, ipc=None):
    """给设置界面用的一行状态说明。"""
    grace = _configured_grace(cfg)
    use_ipc = bool(isinstance(cfg, dict) and cfg.get("classisland_ipc"))
    if use_ipc:
        live = ipc.raw(max_age) if ipc is not None else None
        if live:
            return _describe_data(live, "IPC · ", grace)
        legacy = read_raw(max_age)
        if legacy:
            return _describe_data(
                legacy, "IPC 未连接，使用插件快照 · ", grace)
        if ipc is None:
            return "IPC 未启动（保存设置后会启动 helper）"
        return "IPC · %s" % ipc.status_text()

    data = read_raw(max_age)
    return _describe_data(data, "", grace)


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


def _describe_data(data, prefix="", grace_minutes=5):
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
    active = effective(data, source=prefix, grace_minutes=grace_minutes)
    grace = grace_minutes
    if active and active.get("segment") == "pre_recess":
        return "%s上一节课后 %d 分钟：沿用「%s」%s" % (
            prefix, grace, active["subject"], period)
    if active and active.get("segment") == "pre_class":
        return "%s下一节课前 %d 分钟：使用「%s」%s" % (
            prefix, grace, active["subject"], period)
    if active and active.get("segment") == "after_school":
        return "%s最后一节课后 %d 分钟内：沿用「%s」" % (
            prefix, grace, active["subject"])
    if data.get("onClass") and subject:
        return "%s当前课程：%s（%s%s）" % (
            prefix, subject, state or "OnClass", period)
    if subject:
        return "%s当前不是上课时间（%s，最近科目 %s%s）" % (
            prefix, state or "未知", subject, period)
    return "%s已连接 ClassIsland（%s，暂无课程）" % (
        prefix, state or "无状态")
