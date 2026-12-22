from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from agentmem_server.domain.enums import EpisodeKind

ENV_FILE = ".env"


class EmbeddingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTMEM_EMBEDDING_", env_file=ENV_FILE, extra="ignore")

    provider: Literal["fastembed", "openai_compatible", "hashing"] = "fastembed"
    model: str = "BAAI/bge-small-en-v1.5"
    dimensions: int | None = None
    base_url: str = "https://api.openai.com/v1"
    api_key: SecretStr | None = None
    timeout_seconds: float = 30.0
    hashing_dimensions: int = 512
    hashing_ngram_sizes: tuple[int, ...] = (3, 4, 5)
    cache_entries: int = Field(default=4096, ge=0)


class ExtractionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTMEM_EXTRACTION_", env_file=ENV_FILE, extra="ignore")

    provider: Literal["none", "anthropic", "openai_compatible"] = "none"
    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    server_fallbacks: bool = True
    base_url: str = ""
    api_key: SecretStr | None = None
    timeout_seconds: float = 60.0
    max_retries: int = 2
    max_output_tokens: int = 4096
    related_fact_limit: int = 20
    min_confidence: float = 0.5
    new_predicate_cardinality: Literal["model", "one", "many"] = "model"
    store_inferred: bool = True


class ResolutionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTMEM_RESOLUTION_", env_file=ENV_FILE, extra="ignore")

    entity_trigram_threshold: float = 0.6
    entity_embedding_threshold: float = 0.88
    entity_match_margin: float = 0.1
    entity_review_trigram_threshold: float = Field(default=0.4, gt=0.0, le=1.0)
    entity_review_embedding_threshold: float = 0.75
    entity_numbers_must_match: bool = True
    entity_semantic_candidates: int = Field(default=50, ge=1, le=1000)
    predicate_embedding_threshold: float = 0.9
    trust_levels: dict[EpisodeKind, int] = Field(
        default_factory=lambda: {
            EpisodeKind.MANUAL: 4,
            EpisodeKind.USER_MESSAGE: 3,
            EpisodeKind.TOOL_RESULT: 2,
            EpisodeKind.DOCUMENT: 2,
            EpisodeKind.AGENT_MESSAGE: 1,
        }
    )
    correction_trust_bonus: int = 1
    inference_trust_penalty: int = 2


class RetrievalSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTMEM_RETRIEVAL_", env_file=ENV_FILE, extra="ignore")

    candidate_pool: int = 50
    rrf_k: int = 60
    link_seed_facts: int = Field(default=5, ge=0)
    link_damping: float = Field(default=0.7, gt=0.0, le=1.0)
    link_hops: int = Field(default=2, ge=1)
    anchor_to_named_entities: bool = True
    confidence_weight: float = 0.005
    recency_weight: float = 0.005
    recency_half_life_days: float = 30.0
    entity_match_threshold: float = Field(default=0.6, gt=0.0, le=1.0)
    fuzzy_threshold: float = 0.2
    text_sample: int = Field(default=1000, ge=1)
    text_common_share: float = Field(default=0.2, gt=0.0, le=1.0)
    text_term_candidates: int = Field(default=200, ge=1)
    relevance_null_sample: int = Field(default=200, ge=0)
    relevance_false_hits: float = Field(default=0.01, gt=0.0)
    statistics_min_sample: int = Field(default=30, ge=1)
    fuzzy_statements: bool = False
    change_note_window_days: float = 30.0
    default_k: int = 10
    max_k: int = 200
    token_counter: str = "tiktoken:o200k_base"
    expire_on_read: bool = True
    vector_index: Literal["hnsw", "none"] = "hnsw"
    vector_index_precision: Literal["half", "full"] = "half"
    hnsw_m: int = Field(default=16, ge=2, le=100)
    hnsw_ef_construction: int = Field(default=64, ge=8, le=1000)
    vector_overfetch: int = Field(default=4, ge=1, le=100)
    vector_index_min_rows: int = Field(default=20_000, ge=0)
    vector_overfetch_growth: int = Field(default=2, ge=2, le=10)
    hnsw_max_ef_search: int = Field(default=1000, ge=10, le=1000)
    hnsw_iterative_scan: Literal["relaxed_order", "strict_order", "off"] = "relaxed_order"
    hnsw_iterative_ef_search: int = Field(default=800, ge=1, le=1000)
    hnsw_max_scan_tuples: int = Field(default=20_000, ge=1)


class JobSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTMEM_JOBS_", env_file=ENV_FILE, extra="ignore")

    workers: int = Field(default=1, ge=0, le=32)
    max_attempts: int = Field(default=5, ge=1, le=50)
    lease_seconds: float = Field(default=300.0, gt=0)
    heartbeat_seconds: float = Field(default=60.0, gt=0)
    backoff_seconds: float = Field(default=2.0, ge=0)
    max_backoff_seconds: float = Field(default=600.0, ge=0)
    poll_seconds: float = Field(default=1.0, gt=0)

    @model_validator(mode="after")
    def _heartbeat_inside_lease(self) -> JobSettings:
        if self.heartbeat_seconds >= self.lease_seconds:
            raise ValueError("jobs.heartbeat_seconds must be shorter than jobs.lease_seconds")
        return self


class EraseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTMEM_ERASE_", env_file=ENV_FILE, extra="ignore")

    vector_probe_threshold: float = 0.97
    redaction_fill: str = Field(default="\u2588", min_length=1, max_length=1)
    min_probe_length: int = 3


class TelemetrySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTMEM_TELEMETRY_", env_file=ENV_FILE, extra="ignore")

    exporter: Literal["none", "otlp", "console"] = "none"
    service_name: str = "agentmem"
    database_spans: bool = True


class RateLimitSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTMEM_RATE_LIMIT_", env_file=ENV_FILE, extra="ignore")

    requests_per_minute: float = Field(default=0.0, ge=0)
    burst: int = Field(default=60, ge=1)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTMEM_", env_file=ENV_FILE, extra="ignore")

    database_url: str = "postgresql://agentmem:agentmem@localhost:5432/agentmem"
    pool_min_size: int = 1
    pool_max_size: int = 10
    reader_pool_max_size: int = Field(default=8, ge=0, le=100)
    database_role: str = "agentmem_app"
    statement_timeout_ms: int = 30_000
    database_jit: bool = False
    idempotency_retention_hours: int = Field(default=24, ge=1)
    batch_max_items: int = Field(default=500, ge=1, le=10_000)
    max_request_bytes: int = Field(default=16 * 1024 * 1024, ge=1024)
    cors_origins: list[str] = Field(default_factory=list)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    extraction: ExtractionSettings = Field(default_factory=ExtractionSettings)
    resolution: ResolutionSettings = Field(default_factory=ResolutionSettings)
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    erase: EraseSettings = Field(default_factory=EraseSettings)
    jobs: JobSettings = Field(default_factory=JobSettings)
    rate_limit: RateLimitSettings = Field(default_factory=RateLimitSettings)
    telemetry: TelemetrySettings = Field(default_factory=TelemetrySettings)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
