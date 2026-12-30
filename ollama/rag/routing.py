"""Fast deterministic route selection for the local Ollama RAG chat."""
import re

ROUTES = {'chat', 'docs', 'ratebook', 'code'}
OVERRIDE = re.compile(r'^/(code|docs|ratebook|chat)\b\s*', re.I)
ALL_PREFIX = re.compile(r'^/all\b\s*', re.I)
GREETINGS = re.compile(
    r'^\s*(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|thanks|thank\s+you|'
    r'thank\s+you\s+so\s+much|how are you|what\s*\'s up)\b', re.I)
CODE_TERMS = re.compile(
    r'\.(?:gsx?|java)\b|\b(?:class|method|function|exception|stack\s+trace|code)\b', re.I)
RATEBOOK_TERMS = re.compile(
    r'\b(?:rate\s*table|rate\s*factor|ratebook|rate\s*book|base\s+rate|state|'
    r'effective\s+date|xml)\b', re.I)


def parse_route_prefix(question):
    """Return (route override, all_sources, question_without_prefixes)."""
    text = question.strip()
    all_sources = False
    match = ALL_PREFIX.match(text)
    if match:
        all_sources = True
        text = text[match.end():].lstrip()
    match = OVERRIDE.match(text)
    route = match.group(1).lower() if match else None
    if match:
        text = text[match.end():].lstrip()
    return route, all_sources, text


def route_question(question, history=None):
    """Choose chat/docs/ratebook/code using overrides and inexpensive rules."""
    override, _all_sources, text = parse_route_prefix(question)
    if override:
        return override
    if GREETINGS.match(text):
        return 'chat'
    if CODE_TERMS.search(text):
        return 'code'
    if RATEBOOK_TERMS.search(text):
        return 'ratebook'
    # For short follow-ups, use the last user turn to retain its subject route.
    if len(text.split()) <= 8 and history:
        previous = next((item.get('content', '') for item in reversed(history)
                         if item.get('role') == 'user'), '')
        if previous:
            if CODE_TERMS.search(previous):
                return 'code'
            if RATEBOOK_TERMS.search(previous):
                return 'ratebook'
    return 'docs'
