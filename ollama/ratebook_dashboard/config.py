"""Local paths and the optional Ollama explanation model."""
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
WORKSPACE_ROOT = APP_DIR.parent
DATA_DIR = APP_DIR / "data"
DATABASE_PATH = Path(os.environ.get("RATEBOOK_DB_PATH", DATA_DIR / "ratebooks.sqlite3")).expanduser()
DEFAULT_RATEBOOK_DIR = Path(os.environ.get("RATEBOOK_XML_DIR", WORKSPACE_ROOT / "data" / "ratebooks")).expanduser()
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = "qwen2.5:3b"
OLLAMA_TIMEOUT_SECONDS = 180
PAGE_SIZE = 100
MAX_FILE_BYTES = int(os.environ.get("RATEBOOK_MAX_FILE_BYTES", str(2 * 1024 * 1024 * 1024)))
