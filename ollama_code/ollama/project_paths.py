"""Stable project paths shared by HTTP, CLI, integrations and retrieval."""
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_DIR = PROJECT_ROOT / 'config'
DATA_DIR = PROJECT_ROOT / 'data'
RATING_DIR = DATA_DIR / 'rating'
RATEBOOKS_DIR = DATA_DIR / 'ratebooks'
RATING_DOCS_DIR = DATA_DIR / 'rating_docs'
INDEX_DIR = DATA_DIR / 'indexes' / 'hybrid_index'
SECRETS_DIR = Path(os.environ.get('APP_SECRETS_DIR', str(PROJECT_ROOT / 'secrets'))).expanduser().resolve()
