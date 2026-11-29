"""OSS 向量 API 的 V4 签名与 HTTP 传输层."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

from .errors import IngestError, OssHttpError
from .models import OssConfig

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def _uri_encode(value: str, keep_slash: bool = False) -> str:
    """按 OSS V4 规则做 URI 编码（保留 ``/`` 时用于路径）."""
    safe = "/-_.~" if keep_slash else "-_.~"
    return urllib.parse.quote(value, safe=safe)


def build_canonical_request(
    method: str,
    canonical_uri: str,
    canonical_query: str,
    headers: dict[str, str],
    payload_marker: str = "UNSIGNED-PAYLOAD",
) -> str:
    """构造 OSS V4 规范请求.

    ``canonical_query`` 直接传入服务端期望的原始查询串（如 ``putVectors``），
    不在这里做 ``name=value`` 归一化：向量 API 的裸查询串没有等号。
    """
    canonical_headers = "".join(
        f"{name.lower()}:{value.strip()}\n"
        for name, value in sorted(
            (name.lower(), value) for name, value in headers.items()
        )
    )
    return "\n".join(
        [
            method,
            canonical_uri,
            canonical_query,
            canonical_headers,
            "",
            payload_marker,
        ]
    )


def sign_v4(
    method: str,
    canonical_uri: str,
    canonical_query: str,
    headers: dict[str, str],
    access_key_id: str,
    access_key_secret: str,
    region: str,
    timestamp: str,
) -> str:
    """计算 OSS V4 签名并返回 ``Authorization`` 头.

    ``timestamp`` 必须是 UTC 的 ``YYYYMMDDTHHMMSSZ`` 格式。
    """
    sign_date = timestamp[:8]
    canonical_request = build_canonical_request(
        method, canonical_uri, canonical_query, headers
    )
    scope = f"{sign_date}/{region}/oss/aliyun_v4_request"
    string_to_sign = "\n".join(
        [
            "OSS4-HMAC-SHA256",
            timestamp,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    date_key = hmac.new(
        ("aliyun_v4" + access_key_secret).encode("utf-8"),
        sign_date.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    region_key = hmac.new(date_key, region.encode("utf-8"), hashlib.sha256).digest()
    service_key = hmac.new(region_key, b"oss", hashlib.sha256).digest()
    signing_key = hmac.new(service_key, b"aliyun_v4_request", hashlib.sha256).digest()
    signature = hmac.new(
        signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return (
        f"OSS4-HMAC-SHA256 Credential={access_key_id}/{scope}," f"Signature={signature}"
    )


def _now_timestamp() -> str:
    """返回 OSS V4 所需的 UTC 时间戳."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _http_request(
    request: urllib.request.Request, timeout: float, retries: int
) -> bytes:
    """发送 HTTPS 请求；对限流/5xx 做指数退避重试，其余错误直接抛出."""
    scheme = urllib.parse.urlparse(request.full_url).scheme.lower()
    if scheme != "https":
        raise IngestError(f"仅允许 https 请求，拒绝 {scheme or '未知'} 协议")

    last_error = ""
    for attempt in range(retries + 1):
        try:
            # 入口已强制 https，故屏蔽 B310 对 file:/自定义协议的静态告警。
            with urllib.request.urlopen(  # nosec B310
                request, timeout=timeout
            ) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", errors="replace")
            last_error = f"HTTP {error.code}: {body[:1200]}"
            if error.code in RETRYABLE_STATUS and attempt < retries:
                time.sleep(2**attempt)
                continue
            raise OssHttpError(error.code, body) from error
        except urllib.error.URLError as error:
            last_error = f"网络错误: {error.reason}"
            if attempt < retries:
                time.sleep(2**attempt)
                continue
            raise IngestError(last_error) from error
    raise IngestError(last_error or "请求失败")


def _oss_vector_request(
    config: OssConfig, operation: str, body: dict[str, Any]
) -> dict[str, Any]:
    """调用一个 OSS 向量 API，返回解析后的 JSON 响应.

    ``operation`` 同时作为裸查询串（如 ``putVectors`` / ``queryVectors``）
    与签名参数；向量 API 不使用 ``name=value`` 形式。
    """
    raw_body = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    # OSS 协议要求 Content-MD5，不能替换为更安全的算法；仅用于传输校验。
    content_md5 = base64.b64encode(  # DevSkim: ignore DS126858
        hashlib.md5(  # DevSkim: ignore DS126858
            raw_body, usedforsecurity=False
        ).digest()
    ).decode("ascii")
    timestamp = _now_timestamp()
    canonical_uri = f"/{_uri_encode(config.bucket_arn, keep_slash=True)}/"
    headers = {
        "content-md5": content_md5,  # DevSkim: ignore DS126858
        "content-type": "application/json",
        "x-oss-content-sha256": "UNSIGNED-PAYLOAD",
        "x-oss-date": timestamp,
    }
    authorization = sign_v4(
        method="POST",
        canonical_uri=canonical_uri,
        canonical_query=operation,
        headers=headers,
        access_key_id=config.access_key_id,
        access_key_secret=config.access_key_secret,
        region=config.region,
        timestamp=timestamp,
    )
    request = urllib.request.Request(
        f"https://{config.host}/?{operation}",
        data=raw_body,
        method="POST",
        headers={
            "Content-MD5": content_md5,  # DevSkim: ignore DS126858
            "Content-Type": "application/json",
            "x-oss-content-sha256": "UNSIGNED-PAYLOAD",
            "x-oss-date": timestamp,
            "Authorization": authorization,
            "User-Agent": "gitpulse-vector-ingest/1.0",
        },
    )
    raw = _http_request(request, config.timeout, config.retries)
    if not raw.strip():
        return {}
    try:
        response = json.loads(raw)
    except json.JSONDecodeError as error:
        preview = raw.decode("utf-8", errors="replace")[:500]
        raise IngestError(f"OSS 响应解析失败: {error}; 响应: {preview}") from error
    if not isinstance(response, dict):
        raise IngestError("OSS 响应不是 JSON 对象")
    return response
