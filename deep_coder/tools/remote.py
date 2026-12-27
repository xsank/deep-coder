"""Shared request validation for the DeepSeek Tools and Files endpoints."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import httpx

from deep_coder.config import ModelConfig


def credentials(model: ModelConfig | None) -> tuple[str, dict[str, str]]:
    if not model or not model.api_key.strip():
        raise ValueError("请先配置 DeepSeek API Key")
    base = model.base_url.rstrip("/").removesuffix("/v1")
    parsed = urlsplit(base)
    if not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment:
        raise ValueError("服务地址无效")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")
    ):
        raise ValueError("远程服务地址必须使用 HTTPS")
    return base, {"Authorization": f"Bearer {model.api_key}"}


def response_data(response: httpx.Response) -> dict[str, Any]:
    if response.status_code != 200:
        reason = {
            400: "请检查参数、文件格式或文档密码",
            401: "请检查 API Key",
            402: "余额不足",
            403: "无权访问接口",
            408: "上传超时",
            413: "文件过大",
            429: "已达到限速或并发限制",
            503: "服务繁忙",
            504: "服务超时",
        }.get(response.status_code, "请检查服务地址及服务状态")
        raise ValueError(f"HTTP {response.status_code}，{reason}")
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("服务响应格式异常")
    # OCR errors after streaming has begun may arrive inside an HTTP 200 response.
    if data.get("error") is not None:
        error = data["error"]
        message = error.get("message", "") if isinstance(error, dict) else ""
        if "password-protected" in str(message):
            raise ValueError("无法识别加密文档")
        if "time" in str(message).lower():
            raise ValueError("识别超时，请拆分文件")
        raise ValueError("服务返回错误，请检查文件格式、大小和页数")
    return data


def failure(exc: Exception) -> str:
    # Avoid disclosing headers, signed URLs or upstream error bodies in model context.
    if isinstance(exc, httpx.TimeoutException):
        return "请求超时，服务端可能仍在处理，请核对用量后再重试"
    if isinstance(exc, httpx.HTTPError):
        return "无法连接 DeepSeek 服务，请检查网络和服务地址"
    if type(exc) is ValueError:
        return str(exc)
    return "参数或服务响应格式异常"
