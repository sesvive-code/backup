"""Optional offline cross-encoder; never downloads models during requests."""
from pathlib import Path
import threading

_CACHE={}
_LOCK=threading.Lock()


def rerank(query,hits,config):
    if not config.reranker_path:return hits, None
    path=Path(config.reranker_path).expanduser().resolve()
    if not path.is_dir():return hits,'Reranker unavailable: configure an existing local model directory.'
    try:
        with _LOCK:
            if str(path) not in _CACHE:
                from sentence_transformers import CrossEncoder
                _CACHE[str(path)]=CrossEncoder(str(path),local_files_only=True)
            scores=_CACHE[str(path)].predict([(query,h['chunk'].text) for h in hits[:config.rerank_candidates]])
        ranked=[]
        for hit,score in zip(hits,scores):
            if float(score)>=config.min_reranker:ranked.append({**hit,'rerank_score':float(score)})
        return sorted(ranked,key=lambda h:-h['rerank_score']),None
    except (ImportError,OSError,RuntimeError) as exc:
        return hits,f'Reranker disabled: {type(exc).__name__}. Using hybrid ranking.'
