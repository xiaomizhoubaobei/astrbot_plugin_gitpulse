"""向量知识库工具的数据模型与默认值."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DEFAULT_MODEL = "text-embedding-v4"
DEFAULT_DIMENSION = 1024
DEFAULT_CHUNK_SIZE = 800
DEFAULT_CHUNK_OVERLAP = 100
DEFAULT_EMBED_BATCH_SIZE = 10
DEFAULT_VECTOR_BATCH_SIZE = 100


@dataclass(frozen=True)
class OssConfig:
    """OSS 向量 Bucket 的连接与签名配置."""

    bucket: str
    index: str
    region: str
    account_id: str
    endpoint: str
    access_key_id: str
    access_key_secret: str
    timeout: float = 60.0
    retries: int = 3

    @property
    def host(self) -> str:
        """返回向量 API 的虚拟主机域名（Bucket 名需带账号 ID 后缀）."""
        return f"{self.bucket}-{self.account_id}.{self.endpoint}"

    @property
    def bucket_arn(self) -> str:
        """返回签名规范 URI 中使用的向量 Bucket ARN."""
        return f"acs:ossvector:{self.region}:{self.account_id}:{self.bucket}"


@dataclass
class IngestOptions:
    """一次导入任务的参数集合."""

    oss: OssConfig
    dashscope_api_key: str
    repo: str = ""
    group: str = ""
    model: str = DEFAULT_MODEL
    dimension: int = DEFAULT_DIMENSION
    chunk_size: int = DEFAULT_CHUNK_SIZE
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP
    embed_batch_size: int = DEFAULT_EMBED_BATCH_SIZE
    vector_batch_size: int = DEFAULT_VECTOR_BATCH_SIZE
    key_prefix: str = "cnb"
    kind: str = "knowledge"
    tags: list[str] = field(default_factory=list)
    dry_run: bool = False
    quiet: bool = False


@dataclass(frozen=True)
class Chunk:
    """一条待写入向量的文本及其元数据."""

    key: str
    text: str
    metadata: dict[str, Any]
