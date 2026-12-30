"""Shared Ollama transport with bounded retries and serialized inference."""
import logging
import os
import threading
import time
from urllib.parse import urlsplit

import httpx
import ollama

from backend.config import model_config as config

logger = logging.getLogger(__name__)
_GATE = threading.BoundedSemaphore(config.MAX_PARALLEL_LLM_REQUESTS)


def available_memory():
    try:
        import psutil
        return psutil.virtual_memory().available
    except (ImportError, OSError):
        return None


def canonical_tag(name):
    return (name if ':' in name.rsplit('/', 1)[-1] else name + ':latest').casefold()


class OllamaManager:
    def __init__(self, host=None, timeout=None, *, client=None, retries=1):
        host = host or os.getenv('OLLAMA_HOST', 'http://localhost:11434')
        timeout = config.task_timeout('reasoning') if timeout is None else timeout
        if host:
            parsed = urlsplit(host if '://' in host else 'http://' + host)
            if parsed.scheme not in {'http', 'https'} or parsed.hostname not in {'localhost', '127.0.0.1', '::1', '0.0.0.0'}:
                raise ValueError('Ollama must use a loopback address')
        # Supply the default explicitly so the SDK cannot fall through to a remote host.
        self.client = client if client is not None else ollama.Client(
            host=host or 'http://localhost:11434', timeout=timeout, trust_env=False,
        )
        self.timeout = timeout
        self.retries = retries

    def list(self):
        return self._retry(self.client.list)

    def health(self):
        installed = {canonical_tag(item.model) for item in self.list().models if item.model}
        return {role: {'model': model, 'installed': canonical_tag(model) in installed}
                for role, model in config.OLLAMA_MODELS.items()}

    def _retry(self, operation):
        for attempt in range(self.retries + 1):
            try:
                return operation()
            except (httpx.TimeoutException, TimeoutError, ConnectionError, httpx.TransportError, ollama.ResponseError) as exc:
                if isinstance(exc, ollama.ResponseError) and exc.status_code not in {429, 502, 503, 504}:
                    raise
                if attempt == self.retries:
                    if isinstance(exc, httpx.TimeoutException):
                        raise TimeoutError('Ollama request timed out') from exc
                    raise
                time.sleep(0.25 * 2**attempt)

    def _request(self, operation, model, stream=False):
        if not _GATE.acquire(timeout=self.timeout):
            raise TimeoutError('Timed out waiting for the Ollama inference slot')
        started = time.monotonic()
        try:
            logger.info('Ollama request model=%s stream=%s', model, stream)
            result = self._retry(operation) if not stream else operation()
            if stream:
                try:
                    yield from result
                finally:
                    close = getattr(result, 'close', None)
                    if close:
                        close()
            else:
                yield result
        except Exception:
            logger.warning('Ollama request failed model=%s', model)
            raise
        finally:
            _GATE.release()
            logger.info('Ollama request finished model=%s elapsed_ms=%.0f',
                        model, (time.monotonic() - started) * 1000)

    def _complete(self, operation, model):
        with_result = self._request(operation, model)
        try:
            return next(with_result)
        finally:
            with_result.close()

    def _context(self, requested, baseline):
        requested = min(requested, config.COMPLEX_CONTEXT_LENGTH)
        if requested > baseline:
            memory = available_memory()
            if memory is None or memory < config.MIN_COMPLEX_MEMORY_BYTES:
                logger.info('Ollama extended context reduced requested=%d selected=%d', requested, baseline)
                return baseline
        return requested

    def chat(self, *, model=None, task='reasoning', stream=False, options=None, keep_alive=None, **request):
        model = model or config.OLLAMA_MODELS[task]
        if model.casefold().endswith(('-cloud', ':cloud')):
            raise ValueError('Cloud models are disabled')
        defaults = config.task_options(task)
        options = {**defaults, **(options or {})}
        options['num_ctx'] = self._context(options['num_ctx'], config.DEFAULT_CONTEXT_LENGTH)
        if 'think' not in request and 'qwen3.5:' in model.casefold():
            request['think'] = False
        operation = lambda: self.client.chat(
            model=model, stream=stream, options=options,
            keep_alive=config.OLLAMA_KEEP_ALIVE if keep_alive is None else keep_alive, **request,
        )
        return self._request(operation, model, stream=True) if stream else self._complete(operation, model)

    def embed(self, *, model=None, keep_alive=None, **request):
        model = model or config.EMBEDDING_MODEL
        if model.casefold().endswith(('-cloud', ':cloud')):
            raise ValueError('Cloud models are disabled')
        return self._complete(lambda: self.client.embed(
            model=model, keep_alive=config.OLLAMA_KEEP_ALIVE if keep_alive is None else keep_alive, **request,
        ), model)
