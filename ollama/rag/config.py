from dataclasses import dataclass, field
import json
import os
from pathlib import Path

from project_paths import PROJECT_ROOT, CONFIG_DIR, INDEX_DIR, RATING_DIR, RATEBOOKS_DIR, RATING_DOCS_DIR, DATA_DIR

BASE = PROJECT_ROOT

# All model names and route-specific generation settings live here.
from backend.config.model_config import (
    REASONING_MODEL as GENERAL_MODEL, CODING_MODEL as CODE_MODEL,
    EMBEDDING_MODEL, OLLAMA_KEEP_ALIVE,
)

ALTERNATE_GENERAL_MODEL = os.getenv('OLLAMA_ALTERNATE_MODEL', GENERAL_MODEL)
OLLAMA_BASE_URL = os.environ.get('OLLAMA_HOST', 'http://localhost:11434')
OLLAMA_REQUEST_TIMEOUT = 90.0
OLLAMA_FIRST_REQUEST_TIMEOUT = 300.0
CHAT_ROUTE_SETTINGS = {
    'chat': {'source_type': None, 'top_k': 0, 'num_ctx': 1024, 'temperature': 0.2,
             'system': 'You are a concise, friendly assistant. Keep small talk brief.'},
    'docs': {'source_type': 'docs', 'top_k': 3, 'num_ctx': 2048, 'temperature': 0.2,
             'system': 'Answer only from the supplied context. If it does not contain the answer, say so. Cite file names.'},
    'ratebook': {'source_type': 'ratebook', 'top_k': 3, 'num_ctx': 2048, 'temperature': 0.0,
                 'system': 'Answer only from the supplied context. Prefer exact parsed table data over raw XML. If the answer is absent, say so. Cite table and file names.'},
    'code': {'source_type': 'code', 'top_k': 3, 'num_ctx': 3072, 'temperature': 0.1,
             'system': 'Answer only from the supplied context. Gosu is similar to Java, but follow the code shown. If the answer is absent, say so. Cite file names and locations.'},
}


def route_settings(config, route):
    """Return a route's prompt/sampling settings with its configured model name."""
    settings = dict(CHAT_ROUTE_SETTINGS[route])
    settings['model'] = config.code_model if route == 'code' else config.general_model
    return settings


@dataclass
class Config:
    directory: Path = INDEX_DIR / 'v2'
    control_directory: Path | None = None
    backend: str = 'local'
    postgres_schema: str = 'rag_rating_v1'
    embedding_dimensions: int = 768
    vector_search: str = 'exact'
    hnsw_ef_search: int = 100
    general_model: str = GENERAL_MODEL
    alternate_general_model: str = ALTERNATE_GENERAL_MODEL
    code_model: str = CODE_MODEL
    embedding_model: str = EMBEDDING_MODEL
    ollama_base_url: str = OLLAMA_BASE_URL
    request_timeout: float = OLLAMA_REQUEST_TIMEOUT
    first_request_timeout: float = OLLAMA_FIRST_REQUEST_TIMEOUT
    keep_alive: str = OLLAMA_KEEP_ALIVE
    embedding_revision: str = ''
    document_prefix: str | None = None
    query_prefix: str | None = None
    collection: str = 'hybrid_v2'
    projects: dict = field(default_factory=lambda: {
        'rating_code': os.environ.get('RATING_DIR',str(RATING_DIR)),
        'rating_docs': os.environ.get('RATING_DOCS_DIR',str(RATING_DOCS_DIR)),
        'ratebooks': os.environ.get('RATEBOOKS_DIR',str(RATEBOOKS_DIR)),
        'general': str(DATA_DIR / 'knowledge')})
    project_extensions: dict = field(default_factory=dict)
    project_source_types: dict = field(default_factory=dict)
    embedding_batch_size: int = 32
    embedding_num_ctx: int = 1024
    chroma_add_batch_size: int = 1000
    hnsw_batch_size: int = 1000
    hnsw_sync_threshold: int = 10000
    index_workers: int = 4
    embedding_timeout: float = OLLAMA_REQUEST_TIMEOUT
    answer_timeout: float = 45.0
    top_k: int = 6
    candidates: int = 24
    rrf_k: int = 60
    max_context_chars: int = 14000
    max_file_bytes: int = 20000000
    max_chunk_tokens: int = 350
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
        # Apply the embedding model's retrieval prompt contract consistently.
        nomic = self.embedding_model.split(':', 1)[0] == 'nomic-embed-text'
        mxbai = self.embedding_model.split(':', 1)[0] == 'mxbai-embed-large'
        if self.document_prefix is None:
            self.document_prefix = 'search_document: ' if nomic else ''
        if self.query_prefix is None:
            self.query_prefix = ('search_query: ' if nomic else
                                 'Represent this sentence for searching relevant passages: ' if mxbai else '')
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
        if set(self.project_source_types)-set(self.projects) or any(
                value not in {'docs', 'ratebook', 'code'} for value in self.project_source_types.values()):
            raise ValueError('Invalid project source type mapping')
        if set(self.project_extensions)-set(self.projects) or any(
                not isinstance(ext,str) or not ext.startswith('.') or len(ext)>16
                for extensions in self.project_extensions.values() for ext in extensions):
            raise ValueError('Invalid per-project extension allowlist')
        self.project_extensions={name:{ext.lower() for ext in extensions}
                                 for name,extensions in self.project_extensions.items()}
        if not 1<=self.top_k<=30 or self.candidates<self.top_k or self.max_context_chars<1000:
            raise ValueError('Invalid retrieval limits')
        if not 1 <= self.embedding_batch_size <= 128 or not 1 <= self.embedding_timeout <= 900 or not 1 <= self.answer_timeout <= 600:
            raise ValueError('Invalid embedding batch size or timeout')
        if not 128 <= self.embedding_num_ctx <= 8192 or not 1 <= self.chroma_add_batch_size <= 10000:
            raise ValueError('Invalid embedding context or Chroma insert batch size')
        if not 100 <= self.hnsw_batch_size <= self.hnsw_sync_threshold <= 1000000:
            raise ValueError('Invalid HNSW bulk loading thresholds')
        if not 1 <= self.index_workers <= 8:
            raise ValueError('Invalid index worker count')
        if not 64 <= self.max_chunk_tokens <= 2000 or not 1 <= self.candidates <= 200:
            raise ValueError('Invalid chunk or candidate limits')
        if self.rrf_k < 1 or self.cache_seconds < 0 or self.refresh_seconds < 1:
            raise ValueError('Invalid ranking/cache/refresh limits')
        if not 0 <= self.relationship_hops <= 4 or not 0 <= self.relationship_limit <= 30:
            raise ValueError('Invalid relationship expansion limits')
        if (not self.embedding_model or not self.general_model or not self.alternate_general_model or not self.code_model or
                not self.ollama_base_url or not self.projects):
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
    if os.environ.get('RAG_EMBEDDING_MODEL'):
        data['embedding_model'] = os.environ['RAG_EMBEDDING_MODEL'].strip()
    if 'RAG_INDEX_DIR' in os.environ:data['directory']=os.environ['RAG_INDEX_DIR']
    embedding_model=data.get('embedding_model',EMBEDDING_MODEL)
    if embedding_model != EMBEDDING_MODEL:
        import re
        suffix=re.sub(r'[^a-z0-9]+','_',embedding_model.lower()).strip('_')[:32]
        data['directory']=Path(data.get('directory',INDEX_DIR/'v2')).with_name(
            Path(data.get('directory',INDEX_DIR/'v2')).name+'-'+suffix)
        data['collection']=(data.get('collection','hybrid_v2')+'_'+suffix)[:63]
    config=Config(**data)
    if config.backend=='local':
        config.control_directory=config.directory
        if resolve_active:
            from .active_index import active_directory
            config.directory=active_directory(config.directory)
    return config
