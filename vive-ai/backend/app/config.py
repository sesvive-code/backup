from pathlib import Path

from pydantic import SecretStr
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=Path(__file__).resolve().parents[1] / ".env", extra="ignore")

    app_name: str = "Sesvive Rating AI"
    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    guidewire_code_path: Path = Path("C:/Users/Administrator/Documents/Data/PC")
    ratebook_path: Path = Path("C:/Users/Administrator/Documents/Data/ratebooks")
    rating_docs_path: Path = Path("C:/Users/Administrator/Documents/Data/rating_docs")
    pghost: str = "localhost"
    pgport: int = 5432
    pgdatabase: str = "rag_data"
    pguser: str = "postgres"
    pgpassword: SecretStr = SecretStr("")
    ollama_base_url: str = "http://localhost:11434"
    ollama_chat_model: str = ""
    ollama_embedding_model: str = "bge-m3"
    ollama_timeout_seconds: int = 180
    embedding_dimension: int = 1024
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: SecretStr = SecretStr("")
    semantic_rag_enabled: bool = True
    keyword_search_enabled: bool = True
    graph_rag_enabled: bool = True
    hybrid_rag_enabled: bool = True
    agentic_rag_enabled: bool = True
    raptor_enabled: bool = True
    retrieval_top_k: int = 10
    retrieval_max_context_tokens: int = 12000
    agent_timeout_seconds: int = 300
    agent_max_iterations: int = Field(default=8, ge=4, le=32)
    agent_max_retries: int = Field(default=2, ge=0, le=3)
    graph_max_depth: int = 4
    graph_max_nodes: int = 200
    embedding_batch_size: int = 16
    raptor_max_depth: int = 3
    raptor_min_cluster_size: int = 3
    raptor_max_cluster_size: int = 15
    raptor_summary_max_tokens: int = 800
    source_include: str = "*"
    max_file_bytes: int = 48 * 1024 * 1024
    ingestion_batch_size: int = Field(default=50, ge=1, le=500)
    ingestion_max_workers: int = Field(default=2, ge=1, le=8)
    reader_token: SecretStr = SecretStr("")
    operator_token: SecretStr = SecretStr("")
    approver_token: SecretStr = SecretStr("")
    reader_scopes: str = "code,ratebooks,documents"
    operator_scopes: str = "code,ratebooks,documents"
    approver_scopes: str = "code,ratebooks,documents"
    cors_origin: str = "http://localhost:4200"
    log_level: str = "INFO"

    @property
    def database_url(self):
        return URL.create("postgresql+psycopg", self.pguser, self.pgpassword.get_secret_value(),
                          self.pghost, self.pgport, self.pgdatabase)

    @property
    def sources(self):
        return {"code": self.guidewire_code_path, "ratebooks": self.ratebook_path, "documents": self.rating_docs_path}

    def allowed_scopes(self, role):
        configured = {"reader": self.reader_scopes, "operator": self.operator_scopes,
                      "approver": self.approver_scopes}[role]
        return sorted(set(self.sources) & {scope.strip() for scope in configured.split(",")})


settings = Settings()
