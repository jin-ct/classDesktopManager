# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""OpenAI-compatible file classification suggestions."""
from __future__ import annotations

import json
import re
import urllib.request


class AIClient:
    def __init__(self, url, model, api_key="", timeout=25, opener=None):
        self.url = str(url or "").strip()
        self.model = str(model or "").strip()
        self.api_key = str(api_key or "").strip()
        self.timeout = max(3, int(timeout))
        self._opener = opener or urllib.request.urlopen

    def suggest(self, filename, source_path, categories):
        """Return ``{"subject": ..., "confidence": 0..100}`` or None."""
        names = [str(name).strip() for name in categories if str(name).strip()]
        if not self.url or not self.model or not names:
            raise ValueError("AI 地址、模型或分类列表未配置完整")
        if not re.match(r"^https?://", self.url, flags=re.I):
            raise ValueError("AI 接口必须使用 http:// 或 https:// 地址")
        prompt = (
            "请根据文件名判断它最可能属于哪个分类。\n"
            "文件名：%s\n"
            "来源完整路径：%s\n"
            "可选分类（只能选一个）：%s\n"
            "只返回 JSON："
            '{"subject":"分类名称","confidence":整数百分比}'
        ) % (filename, source_path, "、".join(names))
        if self.url.rstrip("/").lower().endswith("/responses"):
            payload = {"model": self.model, "input": prompt}
        else:
            payload = {
                "model": self.model,
                "temperature": 0,
                "messages": [
                    {"role": "system",
                     "content": "你是文件分类助手，只输出符合要求的 JSON。"},
                    {"role": "user", "content": prompt},
                ],
            }
        request = urllib.request.Request(
            self.url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        with self._opener(request, timeout=self.timeout) as response:
            raw = response.read(2 * 1024 * 1024)
        data = json.loads(raw.decode("utf-8"))
        result = _extract_result(data)
        subject = str(result.get("subject") or "").strip()
        if subject not in names:
            return None
        return {
            "subject": subject,
            "confidence": _confidence(result.get("confidence")),
        }

    def _headers(self):
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "classDesktopManager-ai/1.0",
        }
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        return headers


def _extract_result(data):
    if isinstance(data, dict):
        if "subject" in data and "confidence" in data:
            return data
        text = data.get("output_text")
        if not isinstance(text, str) and data.get("choices"):
            choice = data["choices"][0] or {}
            message = choice.get("message") or {}
            text = message.get("content")
            if isinstance(text, list):
                text = "".join(
                    str(part.get("text") or "") if isinstance(part, dict)
                    else str(part) for part in text)
        if not isinstance(text, str) and data.get("output"):
            pieces = []
            for item in data.get("output") or []:
                for part in item.get("content") or []:
                    if isinstance(part, dict):
                        pieces.append(str(part.get("text") or ""))
            text = "".join(pieces)
        if isinstance(text, str):
            parsed = _parse_json_text(text)
            if isinstance(parsed, dict):
                return parsed
    raise ValueError("AI 返回内容不是可识别的 JSON")


def _parse_json_text(text):
    value = text.strip()
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*", "", value, flags=re.I)
        value = re.sub(r"\s*```$", "", value)
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", value, flags=re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def _confidence(value):
    try:
        number = float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(100.0, number))
