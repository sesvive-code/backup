"""Generate clear technical answers with the configured local reasoning model."""
from backend.config.model_config import task_timeout
from .ollama_manager import OllamaManager


def generate(messages, *, model=None, host=None, timeout=None, output_schema=None,
             keep_alive=None, num_ctx=None, num_predict=None, task='reasoning'):
    options = {key: value for key, value in {'num_ctx': num_ctx, 'num_predict': num_predict}.items()
               if value is not None}
    response = OllamaManager(host, timeout if timeout is not None else task_timeout(task)).chat(
        model=model, task=task, messages=messages, keep_alive=keep_alive, options=options, format=output_schema,
    )
    return (response.message.content or '').strip()
