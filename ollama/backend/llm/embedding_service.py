"""Use a fixed embedding contract for each index."""
from .ollama_manager import OllamaManager


def embed_batch(config, texts, manager=None):
    manager = manager or OllamaManager(config.ollama_base_url, config.embedding_timeout)
    return manager.embed(model=config.embedding_model, input=texts, truncate=False,
                         keep_alive=config.keep_alive,
                         options={'num_ctx': config.embedding_num_ctx})['embeddings']
