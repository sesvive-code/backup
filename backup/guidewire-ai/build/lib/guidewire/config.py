"""Load local application settings from TOML with environment overrides."""
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

BASE = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Settings:
    sources: dict[str, Path]
    state: Path
    workers: int
    file_batch: int
    max_file_bytes: int
    ocr: bool
    ollama: dict
    chroma: dict

    @property
    def database(self):
        return self.state / 'metadata.sqlite3'

    @classmethod
    def load(cls):
        path = Path(os.environ.get('GUIDEWIRE_AI_CONFIG', BASE / 'config.toml')).resolve()
        with path.open('rb') as stream:
            config = tomllib.load(stream)
        app = config['app']
        roots = {project: (path.parent / value).resolve() for project, value in config['sources'].items()}
        if root := os.environ.get('GUIDEWIRE_ROOT'):
            root = Path(root).resolve()
            paths = {'policycenter': 'PC', 'java': 'PC & Java', 'ratebooks': 'ratebooks', 'documents': 'rating_docs'}
            roots = ({name: root / folder for name, folder in paths.items() if (root / folder).is_dir()}
                     if (root / 'PC').is_dir() else {'policycenter': root})
        ollama = config['ollama']
        ollama['url'] = os.environ.get('OLLAMA_HOST', ollama['url'])
        url = urlsplit(ollama['url'])
        valid_hosts = {'127.0.0.1', 'localhost', '::1'}
        if url.scheme not in {'http', 'https'} or url.hostname not in valid_hosts or url.username or url.path not in {'', '/'}:
            raise ValueError('Use a loopback Ollama URL')
        if config['chroma']['host'] not in valid_hosts:
            raise ValueError('Use a loopback Chroma server')
        if not 1 <= app['workers'] <= 16 or not 1 <= app['file_batch'] <= 128:
            raise ValueError('Invalid worker or file batch size')
        if not 1 <= ollama['embed_batch'] <= 32 or not 1024 <= ollama['context'] <= ollama['complex_context'] <= 16384:
            raise ValueError('Invalid Ollama batch or context size')
        return cls(roots, (path.parent / app['state']).resolve(), app['workers'], app['file_batch'],
                   app['max_file_mib'] * 1024**2, os.environ.get('GUIDEWIRE_OCR', str(app['ocr'])).lower() in {'1','true'},
                   ollama, config['chroma'])
