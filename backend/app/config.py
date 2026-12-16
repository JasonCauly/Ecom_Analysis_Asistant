from pydantic_settings import BaseSettings, SettingsConfigDict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent  # 后端项目的根路径


class Settings(BaseSettings):
    DATABASE_URL: str
    JWT_SECRET_KEY: str
    JWT_EXPIRE_HOURS: int = 24
    JWT_ALGORITHM: str = "HS256"

    LLM_BASE_URL: str = ""
    LLM_API_KEY: str = ""
    LLM_MODEL: str = ""
    LLM_TIMEOUT_SECONDS: float = 60.0  # 为一次模型请求设置 60 秒的网络等待超时。

    EMBEDDING_BASE_URL: str = ""
    EMBEDDING_API_KEY: str = ""
    EMBEDDING_MODEL: str = ""
    EMBEDDING_TIMEOUT_SECONDS: float = 15.0  # 限制网络等待，避免长时间无反馈。

    VISION_BASE_URL: str = ""
    VISION_API_KEY: str = ""
    VISION_MODEL: str = ""
    VISION_TIMEOUT_SECONDS: float = 90.0  # 视觉模型图片描述请求超时时间（秒）。

    # 可选重排模型配置；任意一项留空时自动降级为 RRF 融合排序。
    RERANK_BASE_URL: str = ""
    RERANK_API_KEY: str = ""
    RERANK_MODEL: str = ""
    RERANK_TIMEOUT_SECONDS: float = 10.0  # 重排接口超时阈值（秒），超时自动降级。

    # 模型参考单价（单位：元 / 百万 tokens），用于估算单次运行与看板累计成本。
    LLM_INPUT_PRICE_PER_1M: float = 2.0
    LLM_OUTPUT_PRICE_PER_1M: float = 8.0
    EMBEDDING_PRICE_PER_1M: float = 0.5
    RERANK_PRICE_PER_1M: float = 0.5
    VISION_INPUT_PRICE_PER_1M: float = 2.0
    VISION_OUTPUT_PRICE_PER_1M: float = 6.0

    # 本地索引的存储目录与集合名
    CHROMA_PERSIST_DIR: str = "data/chroma"
    CHROMA_COLLECTION: str = "ecom_texts"

    QUERY_DATABASE_URL: str = ""

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )


settings = Settings()

# 以 backend 为基准定位索引目录
CHROMA_DIR = BASE_DIR / settings.CHROMA_PERSIST_DIR

UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_FILE_SIZE = 100 * 1024 * 1024  # 100M

ALLOWED_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".zip",
}
