"""向量知识库工具的异常类型."""

from __future__ import annotations


class IngestError(RuntimeError):
    """脚本可预期的失败（配置、网络、API 返回错误等）."""


class OssHttpError(IngestError):
    """OSS 返回非 2xx 响应；保留状态码供调用方决定是否降级."""

    def __init__(self, status: int, body: str) -> None:
        """记录 HTTP 状态码与响应体摘要."""
        super().__init__(f"HTTP {status}: {body[:1200]}")
        self.status = status
