"""Root allowlists and secret exclusions apply before reads and after retrieval."""
from pathlib import Path
import re
import os

SKIP_DIRS={'.git','.venv','node_modules','__pycache__','dist','target','build','.angular',
           'index_db','index_db_old','hybrid_index','indexes','secrets','.aws','.ssh','.codex','.agents'}
EXTENSIONS={'.java','.py','.ts','.tsx','.js','.jsx','.html','.css','.scss','.sql','.json','.yaml','.yml',
            '.md','.rst','.txt','.csv','.tsv','.go','.rs','.rb','.cs','.c','.cpp','.h','.hpp',
            '.sh','.bash','.kt','.kts','.scala','.ipynb','.log','.toml','.ini','.cfg','.vue','.svelte','.pdf','.docx','.pptx','.properties','.xml','.xlsx','.gs','.gsx','.gr'}
SECRET_NAME=re.compile(r'(credential|token|secret|private.?key|database.local|config.local|\.env(?:\.|$)|id_rsa|id_ed25519)',re.I)
SECRET_VALUE=re.compile(r'(?im)(?:password|client_secret|api[_-]?key|access_token|refresh_token)["\x27]?\s*[=:]\s*["\x27]?[^\s,"\x27}]{6,}')


def permitted(path,root):
    path,root=Path(path),Path(root).resolve()
    try:
        relative=path.resolve().relative_to(root)
    except (ValueError,OSError):return False
    return (path.is_file() and not path.is_symlink() and
            not any(part in SKIP_DIRS for part in relative.parts) and
            not SECRET_NAME.search(path.name) and not path.name.startswith('~$') and
            path.suffix.lower() in EXTENSIONS)


def files(root,max_bytes):
    root=Path(root)
    if not root.exists():return
    for folder,dirs,names in os.walk(root,followlinks=False):
        dirs[:]=sorted(d for d in dirs if d not in SKIP_DIRS and not Path(folder,d).is_symlink())
        for name in sorted(names):
            path=Path(folder,name)
            if permitted(path,root) and path.stat().st_size<=max_bytes:
                yield path


def safe_source(metadata, projects):
    root = projects.get(metadata.get('project'))
    if not root:
        return False
    # A project name alone is insufficient when its configured root changes.
    if metadata.get('source_root') != str(Path(root).resolve()):
        return False
    try:
        path = Path(root) / metadata['path']
        if not permitted(path, root):
            return False
        stat = path.stat()
        return (metadata.get('mtime_ns') == stat.st_mtime_ns and
                metadata.get('file_size') == stat.st_size)
    except (OSError, KeyError):
        return False


def synthetic_ratebook(path):
    """Recognize explicit synthetic fixtures even if copied into the live folder."""
    path = Path(path)
    if path.suffix.lower() != '.xml':
        return False
    try:
        with path.open('rb') as stream:
            header = stream.read(8192)
        return bool(re.search(rb'<(?:[A-Za-z_][\w.-]*:)?DemoData>\s*true\s*</', header, re.I))
    except OSError:
        return False
