import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
load_dotenv(ROOT.parent / ".env")
DATA = Path(os.getenv("RAG_DATA_DIR") or ROOT.parent / "data")
PC = Path(os.getenv("PC_CODE_DIR") or r"C:\Users\Administrator\Documents\Data\PC")
SOURCES = {
    "ratebooks": DATA / "ratebooks",
    "rating_docs": DATA / "rating_docs",
    "pc_code": Path(os.getenv("PC_GOSU_SOURCE") or PC / "modules" / "configuration" / "gsrc"),
}
OLLAMA = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
CHAT_MODEL = os.getenv("OLLAMA_CHAT_MODEL", "qwen3:8b")
EMBED_MODEL = os.getenv("PLATFORM_EMBED_MODEL", "bge-m3")
DIMENSION = int(os.getenv("PLATFORM_EMBED_DIM", "1024"))
THRESHOLD = float(os.getenv("PLATFORM_MIN_SIMILARITY", "0.55"))
BATCH = int(os.getenv("PLATFORM_EMBED_BATCH", "16"))
TOP_K = int(os.getenv("PLATFORM_TOP_K", "6"))
if not (1 <= DIMENSION <= 16000 and 1 <= BATCH <= 64 and 1 <= TOP_K <= 20 and -1 <= THRESHOLD <= 1):
    raise ValueError("Invalid platform embedding or retrieval settings.")
