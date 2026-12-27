# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""OpenAI-compatible file classification suggestions."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit


class AIClient:
    def __init__(self, url, model, api_key="", timeout=60, opener=None):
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
        original_path = urlsplit(self.url).path.rstrip("/").lower()
        if original_path.endswith("/responses"):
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
        candidates = self._endpoint_candidates()
        raw = None
        for index, url in enumerate(candidates):
            endpoint_payloads = [payload]
            while endpoint_payloads:
                current_payload = endpoint_payloads.pop(0)
                request_data = json.dumps(
                    current_payload, ensure_ascii=False).encode("utf-8")
                request = urllib.request.Request(
                    url,
                    data=request_data,
                    headers=self._headers(),
                    method="POST",
                )
                try:
                    with self._opener(
                            request, timeout=self.timeout) as response:
                        raw = response.read(2 * 1024 * 1024)
                    break
                except urllib.error.HTTPError as exc:
                    status = int(exc.code or 0)
                    detail = _http_error_detail(exc)
                    if ("temperature" in current_payload
                            and status in (400, 422)
                            and _temperature_rejected(detail)):
                        # GPT-5 / o-series and several compatible reasoning
                        # services reject an explicit temperature. Omit only
                        # that optional field and retry the same endpoint.
                        without_temperature = dict(current_payload)
                        without_temperature.pop("temperature", None)
                        endpoint_payloads.append(without_temperature)
                        continue
                    if (index + 1 < len(candidates)
                            and _missing_endpoint(status, detail)):
                        break
                    raise RuntimeError(
                        "AI 请求失败：HTTP %d；实际请求：%s%s"
                        % (status, _safe_url(url), detail)) from exc
            if raw is not None:
                break
        if raw is None:
            raise RuntimeError("AI 请求失败：没有可用的接口地址")
        try:
            # json.loads accepts bytes and correctly detects UTF-8/16/32
            # BOMs, which several local OpenAI-compatible servers emit.
            data = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("AI 返回内容不是有效的 JSON 响应") from exc
        result = _extract_result(data)
        subject = _canonical_subject(result.get("subject"), names)
        if subject is None:
            return None
        return {
            "subject": subject,
            "confidence": _confidence(result.get("confidence")),
        }

    def _endpoint_candidates(self):
        """Accept a service base URL or an explicit compatible endpoint."""
        parts = urlsplit(self.url)
        host = (parts.hostname or "").lower()
        lower_path = parts.path.lower()
        if host in ("api-docs.deepseek.com", "chat.deepseek.com"):
            return ["https://api.deepseek.com/chat/completions"]
        if host == "platform.openai.com" and "/docs" in lower_path:
            return ["https://api.openai.com/v1/chat/completions"]
        path = parts.path.rstrip("/")
        lower = path.lower()
        if (lower.endswith("/chat/completions")
                or lower.endswith("/responses")):
            return [urlunsplit((
                parts.scheme, parts.netloc, path, parts.query, ""))]

        root = urlunsplit((
            parts.scheme, parts.netloc, path, parts.query, ""))

        def with_path(suffix):
            new_path = path.rstrip("/") + suffix
            return urlunsplit((
                parts.scheme, parts.netloc, new_path, parts.query, ""))

        if not path:
            return [
                with_path("/chat/completions"),
                with_path("/v1/chat/completions"),
            ]
        primary = root.rstrip("/") + "/chat/completions"
        candidates = [primary]
        # A pasted URL may include a docs/console path or an unexpected API
        # prefix. Only after the primary path reports "not found" do we try
        # the two standard locations at the service origin.
        for suffix in ("/chat/completions", "/v1/chat/completions"):
            fallback = urlunsplit((
                parts.scheme, parts.netloc, suffix, parts.query, ""))
            if fallback != primary and fallback not in candidates:
                candidates.append(fallback)
        return candidates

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
    if isinstance(data, str):
        parsed = _parse_json_text(data)
        return _extract_result(parsed)
    if isinstance(data, dict):
        if "subject" in data and "confidence" in data:
            return data
        text = data.get("output_text")
        if not isinstance(text, str) and data.get("choices"):
            choice = data["choices"][0] or {}
            message = choice.get("message") or {}
            text = message.get("content")
            if text is None:
                text = choice.get("text")
            if isinstance(text, list):
                text = "".join(
                    _response_part_text(part) if isinstance(part, dict)
                    else str(part) for part in text)
            elif isinstance(text, dict):
                if "subject" in text and "confidence" in text:
                    return text
                text = _response_part_text(text)
        if not isinstance(text, str) and data.get("output"):
            pieces = []
            for item in data.get("output") or []:
                if not isinstance(item, dict):
                    continue
                content = item.get("content") or []
                if isinstance(content, str):
                    pieces.append(content)
                for part in content:
                    if isinstance(part, dict):
                        pieces.append(_response_part_text(part))
            text = "".join(pieces)
        if isinstance(text, str):
            parsed = _parse_json_text(text)
            if isinstance(parsed, dict):
                return parsed
    raise ValueError("AI 返回内容不是可识别的 JSON")


def _response_part_text(part):
    value = part.get("text", "")
    if isinstance(value, dict):
        value = value.get("value", "")
    return str(value or "")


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
    if isinstance(value, bool):
        return 0.0
    try:
        text = str(value).strip()
        has_percent_sign = text.endswith(("%", "％"))
        raw = text.rstrip("%％").strip()
        number = float(raw)
    except (TypeError, ValueError):
        return 0.0
    decimal_fraction = (
        not has_percent_sign and "." in raw and 0.0 < number <= 1.0)
    if decimal_fraction:
        # Some models answer 0.86 instead of 86 despite the prompt asking for
        # an integer percentage. Treat that normalized fraction as 86%.
        number *= 100.0
    return max(0.0, min(100.0, number))


def _canonical_subject(value, names):
    mapping = {str(name).strip().casefold(): str(name).strip()
               for name in names if str(name).strip()}
    text = str(value or "").strip()
    candidates = [text]
    cleaned = text.strip(" \t\r\n\"'`“”‘’。．.，,；;：:")
    if cleaned != text:
        candidates.append(cleaned)
    for candidate in candidates:
        matched = mapping.get(candidate.casefold())
        if matched is not None:
            return matched
    return None


def _temperature_rejected(detail):
    text = str(detail or "").casefold()
    return "temperature" in text and any(
        word in text for word in (
            "unsupported", "not supported", "invalid", "unknown",
            "does not support", "不支持", "无效",
        ))


def _missing_endpoint(status, detail):
    if status in (404, 405):
        return True
    if status not in (400, 422):
        return False
    text = str(detail or "").casefold()
    return any(marker in text for marker in (
        "not found", "invalid url", "invalid path", "no route",
        "unknown endpoint", "unknown path", "unrecognized request url",
        "unsupported path", "no handler", "找不到", "路径不存在",
    ))


def _safe_url(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = "[%s]" % host
    try:
        port = parts.port
    except ValueError:
        port = None
    if port:
        host = "%s:%d" % (host, port)
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def _http_error_detail(exc):
    try:
        raw = exc.read(4096)
        text = raw.decode("utf-8", errors="replace").strip()
    except Exception:
        return ""
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text)
    return "；响应：" + text[:500]
