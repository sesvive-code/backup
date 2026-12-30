"""Load local application settings from TOML with environment overrides."""
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, field_validator

BASE = Path(__file__).resolve().parents[1]


def allowed_hosts():
    extra = [host.strip().lower() for host in os.getenv('GUIDEWIRE_ALLOWED_HOSTS', '').split(',') if host.strip()]
    if any(not re.fullmatch(r'[a-z0-9]+(?:[.-][a-z0-9]+)*', host) for host in extra):
        raise ValueError('GUIDEWIRE_ALLOWED_HOSTS must contain exact hostnames or IPv4 addresses without ports')
    return ['localhost', '127.0.0.1', '[::1]', 'testserver', *extra]


def browser_url(variable, default):
    address = os.getenv(variable, default).strip()
    url = urlsplit(address)
    if (url.scheme not in {'http', 'https'} or not url.hostname or url.username is not None
            or url.query or url.fragment or any(c.isspace() or c == '\\' for c in address)):
        raise ValueError(f'{variable} must be an absolute HTTP or HTTPS URL')
    return address


class ImpactMapping(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    destination_table: str = Field(min_length=1, max_length=200)
    fields: dict[str, str]

    @field_validator('fields')
    @classmethod
    def distinct_fields(cls, value):
        if any(not key.strip() or not name.strip() for key,name in value.items()) or len(set(value.values())) != len(value):
            raise ValueError('Map each source field to a distinct destination field')
        return value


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
    postgres_dsn: str = ""
    impact_mappings: dict[str, dict[str, ImpactMapping]] = field(default_factory=dict)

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
        if 'embed_threads' in ollama and (type(ollama['embed_threads']) is not int or not 1 <= ollama['embed_threads'] <= 128):
            raise ValueError('Invalid Ollama embedding thread count')
        return cls(roots, (path.parent / app['state']).resolve(), app['workers'], app['file_batch'],
                   app['max_file_mib'] * 1024**2, os.environ.get('GUIDEWIRE_OCR', str(app['ocr'])).lower() in {'1','true'},
                   ollama, config['chroma'],
                   os.environ.get('GUIDEWIRE_POSTGRES_DSN', ''),
                   {target:{table:ImpactMapping.model_validate(mapping) for table,mapping in tables.items()}
                    for target,tables in config.get('impact_mappings',{}).items()})
