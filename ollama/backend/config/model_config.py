"""Defaults for local Ollama execution. Override model tags before startup."""
import os

REASONING_MODEL = os.getenv('OLLAMA_REASONING_MODEL', 'qwen3.5:4b-q4_K_M')
CODING_MODEL = os.getenv('OLLAMA_CODING_MODEL', 'qwen2.5-coder:7b')
EMBEDDING_MODEL = 'nomic-embed-text'
OLLAMA_MODELS = {'reasoning': REASONING_MODEL, 'coding': CODING_MODEL, 'embedding': EMBEDDING_MODEL}
DEFAULT_CONTEXT_LENGTH = int(os.getenv('OLLAMA_DEFAULT_CONTEXT', '8192'))
COMPLEX_CONTEXT_LENGTH = int(os.getenv('OLLAMA_COMPLEX_CONTEXT', '16384'))
MAX_PARALLEL_LLM_REQUESTS = 1
MIN_COMPLEX_MEMORY_BYTES = int(os.getenv('OLLAMA_COMPLEX_FREE_MIB', '6144')) * 1024**2
OLLAMA_KEEP_ALIVE = os.getenv('OLLAMA_KEEP_ALIVE', '30s')


def task_options(task):
    prefix = 'OLLAMA_' + task.upper()
    return {
        'num_ctx': int(os.getenv(prefix + '_CONTEXT', str(DEFAULT_CONTEXT_LENGTH))),
        'temperature': float(os.getenv(prefix + '_TEMPERATURE', '0.1')),
        'num_predict': int(os.getenv(prefix + '_PREDICT', '512')),
    }


def task_timeout(task):
    return float(os.getenv('OLLAMA_' + task.upper() + '_TIMEOUT', '90'))
