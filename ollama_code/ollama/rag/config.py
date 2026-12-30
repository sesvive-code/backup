from dataclasses import dataclass, field
import json
import os
from pathlib import Path

from project_paths import PROJECT_ROOT, CONFIG_DIR, INDEX_DIR, RATING_DIR, RATEBOOKS_DIR, RATING_DOCS_DIR, DATA_DIR

BASE = PROJECT_ROOT


@dataclass
class Config:
    directory: Path = INDEX_DIR / 'v2'
    control_directory: Path | None = None
    backend: str = 'local'
    postgres_schema: str = 'rag_rating_v1'
    embedding_dimensions: int = 768
    vector_search: str = 'exact'
    hnsw_ef_search: int = 100
    embedding_model: str = 'nomic-embed-text'
    embedding_revision: str = ''
    document_prefix: str | None = None
    query_prefix: str | None = None
    collection: str = 'hybrid_v2'
    projects: dict = field(default_factory=lambda: {
        'rating_code': os.environ.get('RATING_DIR',str(RATING_DIR)),
        'rating_docs': os.environ.get('RATING_DOCS_DIR',str(RATING_DOCS_DIR)),
        'ratebooks': os.environ.get('RATEBOOKS_DIR',str(RATEBOOKS_DIR)),
        'general': str(DATA_DIR / 'knowledge')})
    embedding_batch_size: int = 16
    embedding_timeout: float = 30.0
    top_k: int = 6
    candidates: int = 24
    rrf_k: int = 60
    max_context_chars: int = 14000
    max_file_bytes: int = 20000000
    max_chunk_tokens: int = 700
    min_bm25: float = 0.3
    max_vector_distance: float = 0.5
    min_rrf: float = 0.0
    reranker_path: str = ''
    rerank_candidates: int = 12
    min_reranker: float = -100.0
    cache_seconds: int = 60
    refresh_seconds: int = 30
    auto_refresh: bool = False
    query_rewrite: bool = False
    max_query_chars: int = 4000
    relationship_hops: int = 2
    relationship_limit: int = 8

    def __post_init__(self):
        import re
        # Nomic's model contract requires different task prefixes for documents
        # and queries; other embedding models default to no prefix.
        nomic = self.embedding_model.split(':', 1)[0] == 'nomic-embed-text'
        if self.document_prefix is None:
            self.document_prefix = 'search_document: ' if nomic else ''
        if self.query_prefix is None:
            self.query_prefix = 'search_query: ' if nomic else ''
        if self.vector_search not in {'exact', 'hnsw'} or not 10 <= self.hnsw_ef_search <= 1000:
            raise ValueError('Invalid vector search mode or ef_search')
        if self.backend not in {'local', 'postgres'}:
            raise ValueError('backend must be local or postgres')
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,47}', self.postgres_schema):
            raise ValueError('Invalid PostgreSQL schema name')
        if not 1 <= self.embedding_dimensions <= 2000:
            raise ValueError('Invalid embedding dimensions (HNSW vector supports up to 2000 here)')
        self.directory=Path(self.directory).expanduser().resolve()
        self.projects={name:str(Path(root).expanduser().resolve()) for name,root in self.projects.items()}
        if not 1<=self.top_k<=30 or self.candidates<self.top_k or self.max_context_chars<1000:
            raise ValueError('Invalid retrieval limits')
        if not 1 <= self.embedding_batch_size <= 128 or not 1 <= self.embedding_timeout <= 600:
            raise ValueError('Invalid embedding batch size or timeout')
        if not 64 <= self.max_chunk_tokens <= 2000 or not 1 <= self.candidates <= 200:
            raise ValueError('Invalid chunk or candidate limits')
        if self.rrf_k < 1 or self.cache_seconds < 0 or self.refresh_seconds < 1:
            raise ValueError('Invalid ranking/cache/refresh limits')
        if not 0 <= self.relationship_hops <= 4 or not 0 <= self.relationship_limit <= 30:
            raise ValueError('Invalid relationship expansion limits')
        if not self.embedding_model or not self.projects:
            raise ValueError('Embedding model and approved project roots are required')


def load_config(resolve_active=True):
    path=Path(os.environ.get('RAG_CONFIG',str(CONFIG_DIR/'rag_config.json')))
    if 'RAG_CONFIG' in os.environ and not path.expanduser().is_file():
        raise ValueError('RAG_CONFIG does not point to an existing JSON file')
    path = path.expanduser()
    data=json.loads(path.read_text()) if path.exists() else {}
    # Config paths resolve relative to the config file, independent of server CWD.
    base = path.expanduser().resolve().parent
    if 'directory' in data:
        data['directory'] = base / Path(data['directory']).expanduser()
    if 'projects' in data:
        data['projects'] = {name: str(base / Path(root).expanduser()) for name, root in data['projects'].items()}
    if 'reranker_path' in data and data['reranker_path']:
        data['reranker_path'] = str(base / Path(data['reranker_path']).expanduser())
    if 'RAG_INDEX_DIR' in os.environ:data['directory']=os.environ['RAG_INDEX_DIR']
    if 'projects' in data:
        data['projects'].setdefault('general', str(DATA_DIR / 'knowledge'))
    config=Config(**data)
    if config.backend=='local':
        config.control_directory=config.directory
        if resolve_active:
            from .active_index import active_directory
            config.directory=active_directory(config.directory)
    return config
