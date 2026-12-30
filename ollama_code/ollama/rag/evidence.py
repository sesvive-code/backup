"""Check explicit source-file mentions against the retrieved evidence, without claiming semantic truth."""
import re

FILE=re.compile(r'(?<![\w/])([A-Za-z0-9_./+-]+?\.(?:java|py|gsx?|tsx?|jsx?|md|pdf|docx|pptx|xml|xlsx|ya?ml|sql))\b')


def check_citations(answer, events):
    sources = '\n'.join(event.get('result', '') for event in events if event.get('tool') in {
        'retrieve_knowledge', 'trace_code_flow', 'ask_rating', 'search_rating_code',
        'search_rating_docs', 'ask_ratebook'})
    # Only source headers authorize a file, not incidental filenames in code,
    # comments, or other retrieved prose. Compare paths when the answer uses one.
    paths = {match.group(1).strip() for match in re.finditer(r'^SOURCE:\s*(.+?)\s*\|', sources, re.M | re.I)}
    if not paths:
        return []  # Legacy deterministic output has a separate citation format.
    names = {path.rsplit('/', 1)[-1] for path in paths}
    mentions = {match.group(1) for match in FILE.finditer(answer)}
    problems = sorted(mention for mention in mentions
                      if (mention not in paths if '/' in mention else mention not in names))
    if not any(path in answer or path.rsplit('/', 1)[-1] in answer for path in paths):
        problems.append('No retrieved source file was cited in the model answer')
    return problems


def evidence_fallback(events,budget=6000):
    blocks=[];used=0
    for event in reversed(events):
        text=event.get('result','')
        for block in text.split('\n\n'):
            if not block.startswith('SOURCE:'):continue
            if used+len(block)>budget:continue
            blocks.append(block);used+=len(block)
        if blocks:break
    return '\n\n'.join(blocks)
