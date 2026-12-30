"""Select generation stages after deterministic operations and evidence retrieval."""
import re

CODE = re.compile(r'\b(?:gosu|java|pcf|class|method|function|implementation|execution flow)\b|\.(?:gsx?|java|pcf)\b', re.I)
COMPLEX = re.compile(r'\b(?:why|trace|impact|end.to.end|complete.*flow|dependenc\w*|how.*differ\w*)\b', re.I)
MATCHING = re.compile(r'\brate\s*book\s+matching\b', re.I)


def select_task(question, sources, *, deterministic=False):
    if deterministic:
        return 'deterministic'
    kinds = set()
    for source in sources:
        path = source['path'].lower()
        kind = source.get('kind', '')
        if source.get('line_start') and path.endswith(('.gs', '.gsx', '.java', '.gsp', '.gr')):
            kinds.add('code')
        elif kind.startswith(('xml', 'rate_', 'parsed_ratebook')) or path.endswith(('.xml', '.pcf', '.eti', '.etx', '.tti', '.ttx')):
            kinds.add('xml')
        else:
            kinds.add('docs')
    if 'code' in kinds and len(kinds) > 1 and COMPLEX.search(question):
        return 'investigation'
    if not MATCHING.search(question) and (('code' in kinds and CODE.search(question))
                                           or ('xml' in kinds and re.search(r'\b(?:xml|pcf)\b', question, re.I))):
        return 'coding'
    return 'reasoning'
