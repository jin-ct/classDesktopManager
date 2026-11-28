# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 classDesktopManager contributors

"""Offline checks for the OpenAI-compatible classification client."""
from __future__ import annotations

import json
import os
import sys
from io import BytesIO
from urllib.error import HTTPError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from dsr import config  # noqa: E402
from dsr.ai_suggest import AIClient  # noqa: E402

ok_all = True


def check(name, condition, extra=""):
    global ok_all
    ok_all = ok_all and bool(condition)
    print("%-4s %s %s" % ("PASS" if condition else "FAIL", name, extra),
          flush=True)


class Response:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit=-1):
        return json.dumps(self.value, ensure_ascii=False).encode("utf-8")


def main():
    check("AI 配置默认关闭",
          config.DEFAULTS["ai_enabled"] is False
          and config.DEFAULTS["lesson_ai_verify"] is False
          and config.DEFAULTS["ai_url"] == ""
          and config.DEFAULTS["ai_model"] == "")
    check("AI 建议默认启用且非上课自动归档默认关闭",
          config.DEFAULTS["ai_use_suggestions"] is True
          and config.DEFAULTS["ai_auto_move_non_lesson"] is False)
    check("AI 询问与自动归档阈值默认为 75/95",
          config.ai_confidence_thresholds({}) == (75, 95))
    check("AI 询问和非上课时自动归档阈值相互独立",
          config.ai_confidence_thresholds({
              "lesson_ai_ask_threshold": 90,
              "lesson_ai_auto_move_threshold": 80,
          }) == (90, 80))
    captured = {}

    def opener(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response({
            "choices": [{
                "message": {
                    "content": "```json\n"
                               '{"subject":"数学","confidence":"86%"}'
                               "\n```"
                }
            }]
        })

    source = r"C:\Users\teacher\Desktop\第三单元数学测试卷.docx"
    client = AIClient(
        "https://example.test/v1/chat/completions",
        "test-model", "secret", opener=opener)
    result = client.suggest(
        os.path.basename(source), source, ["数学", "英语"])
    check("解析 AI 分类和百分比",
          result == {"subject": "数学", "confidence": 86.0}, repr(result))
    payload = json.loads(captured["request"].data.decode("utf-8"))
    prompt = payload["messages"][1]["content"]
    check("请求包含文件名、完整路径和全部分类",
          "第三单元数学测试卷.docx" in prompt
          and source in prompt and "数学、英语" in prompt)
    check("请求携带模型与 Bearer 密钥",
          payload["model"] == "test-model"
          and captured["request"].get_header("Authorization")
          == "Bearer secret")
    check("完整端点不会被重复拼接",
          captured["request"].full_url
          == "https://example.test/v1/chat/completions")

    deepseek_calls = []

    def deepseek_opener(request, timeout):
        deepseek_calls.append(request.full_url)
        return Response({
            "choices": [{"message": {
                "content": '{"subject":"数学","confidence":94}'
            }}]
        })

    deepseek = AIClient(
        "https://api.deepseek.com", "deepseek-chat",
        "secret", opener=deepseek_opener)
    result = deepseek.suggest(
        "第三单元练习.pdf", "C:\\Desktop\\第三单元练习.pdf", ["数学", "英语"])
    check("DeepSeek 根地址自动补全 Chat Completions 路径",
          result == {"subject": "数学", "confidence": 94.0}
          and deepseek_calls == [
              "https://api.deepseek.com/chat/completions"])

    v1_calls = []

    def v1_opener(request, timeout):
        v1_calls.append(request.full_url)
        return Response({
            "choices": [{"message": {
                "content": '{"subject":"英语","confidence":88}'
            }}]
        })

    AIClient(
        "https://api.deepseek.com/v1", "deepseek-chat",
        opener=v1_opener).suggest("english.pdf", "C:\\english.pdf",
                                  ["数学", "英语"])
    check("DeepSeek /v1 基地址自动补全子路径",
          v1_calls == [
              "https://api.deepseek.com/v1/chat/completions"])

    docs_calls = []

    def docs_opener(request, timeout):
        docs_calls.append(request.full_url)
        return Response({
            "choices": [{"message": {
                "content": '{"subject":"数学","confidence":88}'
            }}]
        })

    AIClient(
        "https://api-docs.deepseek.com/zh-cn/", "deepseek-chat",
        opener=docs_opener).suggest(
            "docs.pdf", "C:\\docs.pdf", ["数学", "英语"])
    check("误填 DeepSeek 文档网页地址时会改用 API 端点",
          docs_calls == [
              "https://api.deepseek.com/chat/completions"])

    fallback_calls = []

    def openai_root_opener(request, timeout):
        fallback_calls.append(request.full_url)
        if len(fallback_calls) == 1:
            raise HTTPError(
                request.full_url, 404, "Not Found", {},
                BytesIO(b'{"error":"not found"}'))
        return Response({
            "choices": [{"message": {
                "content": '{"subject":"数学","confidence":88}'
            }}]
        })

    result = AIClient(
        "https://example.test", "test-model",
        opener=openai_root_opener).suggest(
            "exercise.pdf", "C:\\exercise.pdf", ["数学", "英语"])
    check("根地址 404 时自动尝试 OpenAI 风格路径",
          result == {"subject": "数学", "confidence": 88.0}
          and fallback_calls == [
              "https://example.test/chat/completions",
              "https://example.test/v1/chat/completions",
          ], repr(fallback_calls))

    def failing_opener(request, timeout):
        raise HTTPError(
            request.full_url, 404, "Not Found", {},
            BytesIO(b'{"error":"not found"}'))

    try:
        AIClient(
            "https://api.deepseek.com?token=TOP_SECRET", "deepseek-chat",
            opener=failing_opener).suggest(
                "x.pdf", "C:\\x.pdf", ["数学"])
        endpoint_error = ""
    except RuntimeError as exc:
        endpoint_error = str(exc)
    check("404 诊断包含实际端点且不泄露 URL 查询参数",
          "/chat/completions" in endpoint_error
          and "TOP_SECRET" not in endpoint_error
          and "HTTP 404" in endpoint_error,
          endpoint_error)

    def responses_opener(request, timeout):
        captured["responses"] = json.loads(
            request.data.decode("utf-8"))
        return Response({"output_text": '{"subject":"英语","confidence":71}'})

    responses = AIClient(
        "https://example.test/v1/responses", "test-model",
        opener=responses_opener)
    result = responses.suggest("song.mp3", "D:\\音乐\\song.mp3", ["数学", "英语"])
    check("兼容 Responses API",
          result == {"subject": "英语", "confidence": 71.0}
          and "input" in captured["responses"])

    def invalid_opener(_request, timeout):
        return Response({"output_text":
                         '{"subject":"不存在的分类","confidence":99}'})

    invalid = AIClient(
        "https://example.test/v1/responses", "test-model",
        opener=invalid_opener)
    check("拒绝分类列表外的 AI 结果",
          invalid.suggest("x.pdf", "C:\\x.pdf", ["数学", "英语"]) is None)
    try:
        AIClient("file:///C:/secret", "test-model").suggest(
            "x.pdf", "C:\\x.pdf", ["数学"])
        unsafe_blocked = False
    except ValueError:
        unsafe_blocked = True
    check("AI 接口限制为 HTTP 或 HTTPS", unsafe_blocked)

    print("\n结果：", "全部通过" if ok_all else "有失败项")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
