"""Validated deployment settings; credentials stay in environment variables."""
from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Settings:
    environment: str = 'development'
    allowed_hosts: tuple[str, ...] = ('localhost', '127.0.0.1', 'testserver')
    username: str = ''
    password: str = ''
    max_concurrent_rag: int = 4

    def __post_init__(self):
        if self.environment not in {'development', 'production'}:
            raise ValueError('APP_ENV must be development or production')
        if not 1 <= self.max_concurrent_rag <= 8:
            raise ValueError('RAG_MAX_CONCURRENT must be between 1 and 8')
        if bool(self.username) != bool(self.password):
            raise ValueError('Set both APP_AUTH_USERNAME and APP_AUTH_PASSWORD')
        if self.environment == 'production':
            if not self.username or len(self.password) < 16:
                raise ValueError('Production requires APP_AUTH_USERNAME and APP_AUTH_PASSWORD (at least 16 characters)')
            if not self.allowed_hosts or any('*' in host for host in self.allowed_hosts) or 'testserver' in self.allowed_hosts:
                raise ValueError('Production requires explicit APP_ALLOWED_HOSTS')

    @classmethod
    def from_env(cls):
        production = os.environ.get('APP_ENV') == 'production'
        hosts = os.environ.get('APP_ALLOWED_HOSTS', '' if production else 'localhost,127.0.0.1,testserver')
        return cls(environment=os.environ.get('APP_ENV', 'development'),
                   allowed_hosts=tuple(h.strip() for h in hosts.split(',') if h.strip()),
                   username=os.environ.get('APP_AUTH_USERNAME', ''),
                   password=os.environ.get('APP_AUTH_PASSWORD', ''),
                   max_concurrent_rag=int(os.environ.get('RAG_MAX_CONCURRENT', '4')))
