"""Centralized loopback-only Ollama transport."""
import base64
import logging
import random
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import gettempdir

import httpx
import psutil
from filelock import FileLock, Timeout

log = logging.getLogger(__name__)
slot = threading.BoundedSemaphore(1)
lock_path = Path(gettempdir()) / 'guidewire-ollama.lock'


class ModelUnavailable(RuntimeError):
    pass


class Ollama:
    def __init__(self, settings):
        self.settings = settings.ollama
        self.client = httpx.Client(base_url=self.settings['url'], timeout=self.settings['timeout'],
                                   trust_env=False, follow_redirects=False)
        self._tags = {}
        self._last_tags = -60.0

    def close(self):
        self.client.close()

    def request(self, method, path, body=None, timeout=None, retries=None):
        retries = self.settings['retries'] if retries is None else retries
        for attempt in range(retries + 1):
            try:
                response = self.client.request(method, path, json=body,
                                               timeout=timeout or self.settings['timeout'])
                response.raise_for_status()
                return response.json()
            except (httpx.TransportError, httpx.HTTPStatusError) as error:
                status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
                if attempt >= retries or status not in {None, 429, 502, 503, 504}:
                    raise
                time.sleep(0.25 * 2**attempt + random.uniform(0, 0.15))

    def tags(self, fresh=False):
        if fresh or time.monotonic() - self._last_tags > 30:
            installed = self.request('GET', '/api/tags', timeout=5)['models']
            self._tags = {item['name'].casefold(): item for item in installed}
            self._last_tags = time.monotonic()
        return self._tags

    def require(self, name):
        if name.casefold().endswith(('-cloud', ':cloud')):
            raise ModelUnavailable('Cloud models are disabled')
        key = name if ':' in name.rsplit('/', 1)[-1] else f'{name}:latest'
        entry = self.tags().get(key.casefold())
        if not entry:
            raise ModelUnavailable(f'Ollama model is unavailable: {name}')
        return entry

    def candidates(self, task, complex=False):
        if task in {'quick_document','worked_example'}:
            try:
                return [self.require(self.settings[task])['name']]
            except ModelUnavailable:
                return self.candidates('reasoning')[:1]
        if task in {'embedding', 'ocr'}:
            return [self.require(self.settings[task])['name']]
        candidates = self.settings[task]
        if not complex or psutil.virtual_memory().available < self.settings['heavy_free_mib'] * 1024**2:
            candidates = candidates[1:]
        installed = self.tags()
        choices = {}
        for tag in candidates:
            entry = installed.get(tag.casefold())
            if entry and not tag.casefold().endswith(('-cloud', ':cloud')):
                choices.setdefault(entry.get('digest') or entry['name'], entry['name'])
        if not choices:
            raise ModelUnavailable(f'No installed local model for {task}')
        return list(choices.values())

    @contextmanager
    def inference(self, task, model, wait, *, interactive=False, background=False):
        started = time.monotonic()
        if not slot.acquire(timeout=wait):
            raise TimeoutError('Local inference slot is busy')
        try:
            def remaining():
                return max(0, wait - (time.monotonic() - started))

            with ExitStack() as locks:
                if interactive or background:
                    priority = FileLock(lock_path.with_name('guidewire-ollama-chat.lock'), timeout=remaining())
                    if interactive:
                        locks.enter_context(priority)
                    else:
                        # A waiting chat takes the shared inference slot before the next bulk batch.
                        with priority:
                            pass
                locks.enter_context(FileLock(lock_path, timeout=remaining()))
                log.info('Ollama start task=%s model=%s', task, model)
                try:
                    yield
                except Exception:
                    log.warning('Ollama failed task=%s model=%s', task, model)
                    raise
                finally:
                    log.info('Ollama finish task=%s model=%s elapsed_ms=%.0f', task, model,
                             1000 * (time.monotonic() - started))
        except Timeout as error:
            raise TimeoutError('Local inference slot is busy') from error
        finally:
            slot.release()

    def embed(self, inputs, *, wait=10, background=False):
        name = self.candidates('embedding')[0]
        options = {'num_ctx': 2048}
        if threads := self.settings.get('embed_threads'):
            options['num_thread'] = min(threads, psutil.cpu_count() or threads)
        with self.inference('embedding', name, wait, background=background):
            output = self.request('POST', '/api/embed', {
                'model': name, 'input': inputs, 'truncate': False, 'keep_alive': self.settings['keep_alive'],
                'options': options,
            })['embeddings']
        if len(output) != len(inputs) or any(len(vector) != self.settings['dimensions'] for vector in output):
            raise ValueError('Embedding dimensions or vector count violate the configured index contract')
        return output

    def chat(self, task, messages, *, complex=False, schema=None, num_predict=512, keep_alive=None, on_ready=None,
             wait_for_slot=45, request_timeout=None, max_attempts=None):
        models = self.candidates(task, complex)[:max_attempts]
        compact = task in {'quick_document','worked_example'}
        for index, model in enumerate(models):
            with self.inference(task, model, wait_for_slot, interactive=task != 'ocr'):
                if on_ready:
                    on_ready()
                enough = psutil.virtual_memory().available >= self.settings['heavy_free_mib'] * 1024**2
                context = self.settings['complex_context'] if task == 'coding' and complex and enough else self.settings['context']
                if compact:
                    context = min(context, 2048)
                if not complex and task in {'coding','reasoning'}:
                    characters = sum(len(message['content']) for message in messages)
                    context = min(context, max(2048, 1024 * ((characters // 3 + num_predict + 1023) // 1024)))
                payload = {'model': model, 'messages': messages, 'stream': False,
                           'keep_alive': self.settings['keep_alive'] if keep_alive is None else keep_alive,
                           'options': {'num_ctx': context, 'temperature': 0.1, 'num_predict': num_predict}}
                if task == 'reasoning' or (compact and model.casefold().startswith('qwen3.5:')):
                    payload['think'] = False
                if schema:
                    payload['format'] = schema
                try:
                    response = self.request('POST', '/api/chat', payload,
                                            timeout=request_timeout or (70 if compact else None), retries=0)
                    answer = (response.get('message', {}).get('content') or '').strip()
                    if answer:
                        return answer, model
                    log.warning('Empty response from local model task=%s model=%s', task, model)
                except httpx.TimeoutException:
                    if index + 1 == len(models):
                        raise
                    log.warning('Switching fallback after timeout task=%s failed_model=%s', task, model)
                except httpx.HTTPStatusError as error:
                    if index + 1 == len(models) or error.response.status_code not in {404, 429, 500, 502, 503, 504}:
                        raise
                    log.warning('Switching fallback task=%s failed_model=%s', task, model)
        raise ModelUnavailable(f'No suitable local model returned an answer for {task}')

    def recognize(self, image):
        model = self.require(self.settings['ocr'])['name']
        details = self.request('POST', '/api/show', {'model': model}, timeout=10)
        if 'vision' not in details.get('capabilities', []):
            raise ModelUnavailable('OCR model does not advertise vision')
        text, _ = self.chat('ocr', [{'role': 'user', 'content': 'Text Recognition:',
                                    'images': [base64.b64encode(image).decode('ascii')]}],
                            num_predict=1024, keep_alive=0)
        if not text:
            raise ValueError('OCR returned empty text')
        return text
