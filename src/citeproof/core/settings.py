"""Cấu hình ứng dụng, chỉ đọc từ biến môi trường tiền tố CITEPROOF_."""

import logging
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from citeproof.core import defaults

logger = logging.getLogger(__name__)

_PLACEHOLDER = "CHANGE_ME_"


def base_url_authority(base_url: str) -> str:
    """`host[:port]` chữ thường của base URL; ValueError khi URL không có host."""
    try:
        parts = urlsplit(base_url.strip())
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"base_url không hợp lệ: {base_url!r}") from exc
    if not host:
        raise ValueError(f"base_url thiếu host (cần dạng https://host/...): {base_url!r}")
    if ":" in host:  # IPv6 literal: hostname bỏ dấu ngoặc, thêm lại để không nhập nhằng với port
        host = f"[{host}]"
    default_port = {"https": 443, "http": 80}.get(parts.scheme.lower())
    return f"{host}:{port}" if port and port != default_port else host


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CITEPROOF_", env_file=".env", extra="ignore", populate_by_name=True
    )

    env: Literal["local", "test", "pilot"] = "local"
    # Tên miền công khai (Caddy đọc cùng biến); pilot bắt buộc, không được là giữ chỗ.
    domain: str | None = None
    # Mật khẩu PostgreSQL của Compose (biến không tiền tố); pilot chỉ kiểm tra có và không phải
    # giữ chỗ, kết nối vẫn dùng `database_url`.
    postgres_password: SecretStr | None = Field(default=None, validation_alias="POSTGRES_PASSWORD")
    database_url: str = "postgresql+psycopg://citeproof:citeproof@localhost:5432/citeproof"
    eval_database_url: str = (
        "postgresql+psycopg://citeproof:citeproof@localhost:5432/citeproof_eval"
    )
    log_level: str = "INFO"
    job_max_attempts: int = 3
    job_backoff_base_seconds: float = 5.0
    # Độ dài lease của một job; worker gia hạn mỗi `job_heartbeat_seconds` khi stage còn chạy.
    job_lock_timeout_seconds: int = 120
    job_heartbeat_seconds: float = 30.0
    worker_poll_interval_seconds: float = 1.0

    # Truy cập LLM (ADR-006, spec §8). Không có khóa: mọi bước LLM giảm cấp tất định.
    anthropic_api_key: SecretStr | None = None
    anthropic_timeout_seconds: float = 120.0
    anthropic_max_retries: int = 2
    # Worker gọi Sonnet/Opus bị từ chối thì server chạy lại trên model dự phòng.
    anthropic_refusal_fallback: bool = True
    # Provider LLM: `anthropic` (mặc định) hoặc máy chủ tương thích OpenAI (OpenAI, Gemini,
    # OpenRouter, Ollama...); chỉ một provider mỗi lần triển khai.
    llm_provider: Literal["anthropic", "openai_compatible"] = "anthropic"
    openai_base_url: str | None = None
    openai_api_key: SecretStr | None = None
    openai_timeout_seconds: float = 600.0
    openai_max_retries: int = 2
    openai_structured_output: Literal["json_schema", "json_object", "none"] = "json_schema"
    openai_send_reasoning_effort: bool = False
    llm_concurrency: int = 4
    # Theo tác vụ (spec §8.2); mặc định ở `core.defaults`, dùng chung với `RunConfig`.
    llm_models: dict[str, str] = Field(default_factory=lambda: dict(defaults.LLM_MODELS))
    llm_effort: dict[str, str] = Field(default_factory=lambda: dict(defaults.LLM_EFFORT))
    llm_max_tokens: dict[str, int] = Field(default_factory=lambda: dict(defaults.LLM_MAX_TOKENS))
    # USD trên 1 triệu token (đầu vào, đầu ra), khóa theo model.
    llm_prices: dict[str, tuple[float, float]] = Field(
        default_factory=lambda: dict(defaults.LLM_PRICES)
    )
    # Embedding cho truy xuất hybrid (chức năng #1, ADR-012): endpoint `/v1/embeddings` tương
    # thích OpenAI. Đặt base URL là bật hybrid cho lần chạy mới; vector phải 1024 chiều.
    embedding_base_url: str | None = None
    embedding_api_key: SecretStr | None = None
    embedding_model: str = "bge-m3"
    # Chỉ gửi tham số `dimensions` khi đặt (OpenAI text-embedding-3: 1024).
    embedding_dimensions: int | None = None
    embedding_batch_size: int = 32
    embedding_timeout_seconds: float = 60.0
    embedding_max_retries: int = 2
    # Hiển thị trên màn hình đồng ý khi bật embedding (pilot bắt buộc).
    embedding_provider_name: str | None = None
    embedding_provider_policy_url: str | None = None
    # Điểm cosine tối thiểu của nhánh vector (0: không lọc); đóng băng vào `RunConfig`.
    retrieval_vector_min_similarity: float = 0.0
    # Giới hạn một lần chạy và số chunk truy xuất; được đóng băng vào `RunConfig` khi tạo run.
    run_max_claims: int = defaults.RUN_MAX_CLAIMS
    run_max_cost_usd: float = defaults.RUN_MAX_COST_USD
    retrieval_k: int = defaults.RETRIEVAL_K

    # Parse PDF (ADR-004): GROBID là chính; URL rỗng thì chỉ dùng pypdfium2 dự phòng.
    grobid_url: str = "http://localhost:8070"
    grobid_timeout_seconds: float = 300.0
    # Bài dài hơn bị từ chối ở S1 (`PAGE_LIMIT_EXCEEDED`).
    max_pages: int = 300
    # PDF nguồn dài hơn không được parse ở S6 (không có chunk, S8 → `SOURCE_PARSE_FAILED`).
    max_source_pages: int = 200
    # Bản mở tải ở S5 (30 MB): lớn hơn thì bỏ qua bản đó. Chỉ client tải nguồn dùng giới hạn
    # này; client kiểm tra URL của tài liệu web giữ giới hạn nhỏ mặc định.
    max_source_bytes: int = 31_457_280

    # Tra cứu metadata ở S3 (spec §7.3, QĐ-06). `contact_email` là email của người vận hành cho
    # "polite pool" (User-Agent và tham số `mailto` của OpenAlex), không bao giờ là email người
    # dùng; None: không gửi email nào. Unpaywall (S5) chỉ được gọi khi có email này.
    contact_email: str | None = None
    semantic_scholar_api_key: SecretStr | None = None
    # Không có khóa, OpenAlex chia một hạn mức nhỏ mỗi ngày cho mọi client cùng IP.
    openalex_api_key: SecretStr | None = None
    # Nguồn trong nước không có DOI (chức năng #2): kho DSpace 7 REST, DSpace OpenSearch (Atom)
    # và CORE (chỉ khi có khóa). Chỉ tra khi chuỗi chính không khớp và tài liệu là tiếng Việt,
    # hoặc là luận văn không có DOI.
    vn_sources_enabled: bool = True
    dspace_rest_urls: list[str] = Field(
        default_factory=lambda: ["https://repository.vnu.edu.vn/server/api"]
    )
    dspace_opensearch_urls: list[str] = Field(default_factory=list)
    core_api_key: SecretStr | None = None
    # Chỉ mục OAI-PMH cục bộ của tạp chí OJS (`cli harvest-oai`); tra không gọi mạng.
    oai_endpoints: list[str] = Field(default_factory=lambda: ["https://vjol.info.vn/index/oai"])
    oai_crawl_delay_seconds: float = 5.0
    # Host được tải PDF galley ở S5 (robots.txt cho phép); VJOL cấm tải nên không có mặc định.
    oai_fulltext_hosts: list[str] = Field(default_factory=list)
    # Số yêu cầu mỗi giây theo nguồn; nguồn không có trong bảng dùng mặc định ở `core.defaults`.
    metadata_rate_limits: dict[str, float] = Field(
        default_factory=lambda: dict(defaults.METADATA_RATE_LIMITS)
    )
    # Số lỗi liên tiếp của một nguồn trong một lần chạy trước khi ngắt mạch nguồn đó.
    metadata_breaker_threshold: int = 3
    metadata_cache_ttl_days: int = 30
    metadata_not_found_ttl_days: int = 7
    metadata_timeout_seconds: float = 15.0
    # Số tài liệu tham khảo S3 kiểm tra song song trong một lần chạy.
    reference_concurrency: int = 4
    # Tra bản lưu trữ archive.org cho tài liệu web (FR-15); màn hình đồng ý nêu archive.org từ
    # 30/11/2026 (gỡ QĐ-42).
    web_archive_lookup: bool = True

    # Giao diện web (spec web UI §7.10). Các giới hạn [ĐX] chốt sau SPK-05.
    storage_dir: Path = Path("var/storage")
    # Backend lưu file (T-202): `local` ghi vào `storage_dir`; `s3` dùng bucket S3-compatible
    # (AWS S3, MinIO, Cloudflare R2). Không đặt khóa truy cập: boto3 dùng chuỗi mặc định
    # (biến AWS_*, IAM role của máy chủ).
    storage_backend: Literal["local", "s3"] = "local"
    s3_bucket: str | None = None
    # Tiền tố khóa trong bucket (ví dụ `pilot`); rỗng: gốc bucket.
    s3_prefix: str = ""
    # Endpoint riêng cho MinIO/R2; None: AWS S3 theo `s3_region`.
    s3_endpoint_url: str | None = None
    s3_region: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: SecretStr | None = None
    # MinIO thường cần `path`; AWS và R2 dùng `auto`/`virtual`.
    s3_addressing_style: Literal["auto", "path", "virtual"] = "auto"
    max_upload_bytes: int = 26_214_400
    max_text_chars: int = 50_000
    max_reference_chars: int = 20_000
    session_ttl_days: int = 14
    runs_per_day: int = 20
    # None: bật Secure cho cookie ở mọi môi trường trừ local.
    cookie_secure: bool | None = None
    login_max_failures_per_email: int = 5
    login_max_failures_per_ip: int = 20
    login_window_minutes: int = 15
    # Người đồng ý trước mốc này phải đồng ý lại (FR-63); 24/11/2026: thêm nguồn tải bản mở
    # (QĐ-43); 30/11/2026: kiểm tra URL tài liệu web và tra archive.org (FR-15); 06/12/2026 (0 giờ
    # giờ Việt Nam): kiểm tra URL của mọi tài liệu không có DOI, không chỉ trang web.
    consent_text_updated_at: datetime = datetime(2026, 12, 5, 17, tzinfo=UTC)
    llm_provider_name: str | None = None
    llm_provider_policy_url: str | None = None
    # Email (đặt lại mật khẩu, chức năng #5): `none` tắt quên mật khẩu qua email, `file` ghi
    # `.eml` vào `mail_dir` (chỉ local), `smtp` gửi qua máy chủ SMTP.
    mail_backend: Literal["none", "file", "smtp"] = "none"
    mail_from: str | None = None
    mail_dir: Path = Path("var/mail")
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_timeout_seconds: float = 10.0
    # URL công khai để dựng link trong email; None: `https://<domain>`, rồi localhost (local).
    # Không bao giờ dựng từ header Host của request (password reset poisoning).
    public_base_url: str | None = None
    password_reset_ttl_minutes: int = 60
    # Số lần yêu cầu đặt lại tối đa mỗi tài khoản mỗi giờ.
    password_reset_max_per_hour: int = 3
    # IP của reverse proxy được tin X-Forwarded-For (phân tách bằng dấu phẩy); rỗng: không tin ai.
    trusted_proxies: str = "127.0.0.1"
    # Giới hạn mỗi IP mỗi phút (trong tiến trình, một process app); upload có hạn riêng chặt hơn.
    rate_limit_per_minute: int = 120
    rate_limit_uploads_per_minute: int = 10

    @model_validator(mode="after")
    def _heartbeat_fits_lease(self) -> Self:
        # Lỡ một nhịp heartbeat (ví dụ DB chậm) vẫn còn hạn lease cho nhịp sau.
        if self.job_heartbeat_seconds * 2 >= self.job_lock_timeout_seconds:
            raise ValueError("job_heartbeat_seconds phải nhỏ hơn nửa job_lock_timeout_seconds")
        return self

    @property
    def llm_configured(self) -> bool:
        if self.llm_provider == "anthropic":
            key = self.anthropic_api_key
            return key is not None and bool(key.get_secret_value().strip())
        return bool(self.openai_base_url and self.openai_base_url.strip())

    @property
    def embedding_configured(self) -> bool:
        return bool(self.embedding_base_url and self.embedding_base_url.strip())

    @model_validator(mode="after")
    def _embedding_base_url_valid(self) -> Self:
        if self.embedding_configured and self.embedding_base_url is not None:
            try:
                base_url_authority(self.embedding_base_url)
            except ValueError as exc:
                raise ValueError(f"embedding_base_url: {exc}") from exc
        return self

    @model_validator(mode="after")
    def _repository_urls_valid(self) -> Self:
        for name in ("dspace_rest_urls", "dspace_opensearch_urls"):
            for url in getattr(self, name):
                try:
                    base_url_authority(url)
                except ValueError as exc:
                    raise ValueError(f"{name}: {exc}") from exc
        return self

    @model_validator(mode="after")
    def _llm_provider_consistent(self) -> Self:
        if self.llm_provider != "openai_compatible":
            return self
        if self.openai_base_url:
            try:
                base_url_authority(self.openai_base_url)
            except ValueError as exc:
                raise ValueError(f"openai_base_url: {exc}") from exc
        if not self.llm_configured:
            return self
        if dict(self.llm_models) == dict(defaults.LLM_MODELS):
            raise ValueError(
                "llm_provider=openai_compatible cần đặt CITEPROOF_LLM_MODELS: "
                "tên model mặc định chỉ dành cho Anthropic"
            )
        self._require_tasks()
        self._require_prices()
        if not self.llm_provider_name:
            logger.warning(
                "Chưa đặt CITEPROOF_LLM_PROVIDER_NAME: màn hình đồng ý sẽ không nêu "
                "tên nhà cung cấp LLM"
            )
        return self

    @model_validator(mode="after")
    def _anthropic_prices(self) -> Self:
        if self.llm_provider == "anthropic" and self.llm_configured:
            self._require_tasks()
            self._require_prices()
        return self

    @model_validator(mode="after")
    def _storage_backend_complete(self) -> Self:
        from citeproof.storage import validate_key  # storage nhập settings: tránh vòng import

        if self.s3_prefix:
            try:
                validate_key(self.s3_prefix)
            except ValueError as exc:
                raise ValueError("CITEPROOF_S3_PREFIX không hợp lệ") from exc
        if self.storage_backend == "s3" and not (self.s3_bucket or "").strip():
            raise ValueError("storage_backend=s3 cần CITEPROOF_S3_BUCKET")
        key_id = self.s3_access_key_id
        secret = self.s3_secret_access_key
        given = [key_id is not None, secret is not None]
        blank = (key_id is not None and not key_id.strip()) or (
            secret is not None and not secret.get_secret_value().strip()
        )
        if any(given) and (not all(given) or blank):
            # Một nửa khóa sẽ bị bỏ qua và boto3 lặng lẽ dùng danh tính mặc định của máy.
            raise ValueError(
                "đặt cả CITEPROOF_S3_ACCESS_KEY_ID lẫn CITEPROOF_S3_SECRET_ACCESS_KEY "
                "(không rỗng), hoặc bỏ cả hai để dùng IAM role"
            )
        return self

    @model_validator(mode="after")
    def _mail_backend_complete(self) -> Self:
        if self.mail_backend != "smtp":
            return self
        missing = [
            self.env_var_name(name)
            for name in ("smtp_host", "mail_from")
            if not (getattr(self, name) or "").strip()
        ]
        if missing:
            raise ValueError("mail_backend=smtp cần " + ", ".join(missing))
        return self

    def public_url(self) -> str:
        """Gốc URL công khai để dựng link trong email, không có `/` cuối."""
        if self.public_base_url and self.public_base_url.strip():
            return self.public_base_url.strip().rstrip("/")
        if self.domain and self.domain.strip():
            return f"https://{self.domain.strip()}"
        return "http://localhost:8000"

    @model_validator(mode="after")
    def _pilot_ready(self) -> Self:
        """Pilot không khởi động khi thiếu cấu hình bắt buộc hoặc còn giá trị giữ chỗ (Q-03)."""
        if self.env != "pilot":
            return self
        problems: list[str] = []
        missing = sorted(self.env_var_name(name) for name in self._pilot_missing())
        if missing:
            problems.append("thiếu: " + ", ".join(missing))
        placeholders: list[str] = []
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if isinstance(value, str) and _PLACEHOLDER in value:
                placeholders.append(self.env_var_name(name))
        if self.mail_backend == "file":
            problems.append("CITEPROOF_MAIL_BACKEND=file chỉ dùng ở local")
        if placeholders:
            problems.append("còn giá trị giữ chỗ CHANGE_ME_ ở: " + ", ".join(sorted(placeholders)))
        if problems:
            raise ValueError("env=pilot " + "; ".join(problems))
        return self

    def _pilot_missing(self) -> list[str]:
        """Tên field bắt buộc ở pilot mà đang rỗng; PR sau thêm điều kiện vào đây."""
        required: tuple[str, ...] = (
            "llm_provider_name",
            "llm_provider_policy_url",
            "domain",
            "postgres_password",
        )
        if self.embedding_configured:
            required += ("embedding_provider_name", "embedding_provider_policy_url")
        missing: list[str] = []
        for name in required:
            value = getattr(self, name)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if value is None or (isinstance(value, str) and not value.strip()):
                missing.append(name)
        return missing

    @classmethod
    def env_var_name(cls, field_name: str) -> str:
        """Tên biến môi trường của field: alias khi có, ngược lại `CITEPROOF_<FIELD>`."""
        alias = cls.model_fields[field_name].validation_alias
        if isinstance(alias, str):
            return alias
        return f"CITEPROOF_{field_name}".upper()

    def _require_tasks(self) -> None:
        missing = sorted(set(defaults.LLM_MODELS) - set(self.llm_models))
        if missing:
            raise ValueError("CITEPROOF_LLM_MODELS thiếu model cho tác vụ: " + ", ".join(missing))

    def _require_prices(self) -> None:
        missing = sorted({m for m in self.llm_models.values() if m not in self.llm_prices})
        if missing:
            raise ValueError(
                "thiếu giá trong CITEPROOF_LLM_PRICES cho model: " + ", ".join(missing)
            )

    def secure_cookies(self) -> bool:
        if self.cookie_secure is not None:
            return self.cookie_secure
        return self.env != "local"


@lru_cache
def get_settings() -> Settings:
    return Settings()
