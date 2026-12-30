"""Real knowledge-source visibility and the existing approved MCP tool agent."""
import importlib.util
import json
import logging
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from backend.schemas import InputModel, Question
from project_paths import SECRETS_DIR
from rag.access import files, safe_source
from rag.config import load_config
from rag.source_groups import SOURCE_GROUPS, group_projects

router = APIRouter(prefix='/api', tags=['Knowledge and connected tools'])
logger = logging.getLogger(__name__)


class LiveQuestion(InputModel):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=100)


class Approval(InputModel):
    conversation_id: str = Field(min_length=1, max_length=100)
    action_id: str = Field(min_length=1, max_length=100)
    approved: bool


class Reset(InputModel):
    conversation_id: str | None = Field(default=None, max_length=100)


class KnowledgeQuestion(Question):
    project: str | None = Field(default=None, max_length=100)


def live_tools():
    try:
        from assistant.web_service import get_live_tools
        return get_live_tools()
    except (ImportError, OSError, ValueError) as exc:
        logger.warning('Live tools unavailable: %s', type(exc).__name__)
        raise HTTPException(503, 'Live tools unavailable. Install requirements.txt and check server configuration.') from exc


@router.get('/knowledge/sources')
def knowledge_sources(project: str = '', q: str = Query('', max_length=200), page: int = Query(1, ge=1), page_size: int = Query(25,ge=1,le=100)):
    config = load_config()
    allowed = set(config.projects)
    selected = group_projects(project, allowed) if project in SOURCE_GROUPS else ({project} if project else allowed)
    if project and not selected:
        raise ValueError('Choose a configured rating source project.')
    indexed, warnings = {}, []
    index_available = True
    try:
        from rag.service import get_service
        service = get_service()
        for chunk in service.store.chunks(allowed):
            key = (chunk.meta['project'], chunk.meta['path'])
            row = indexed.setdefault(key, {'chunks':0,'fresh':0})
            row['chunks'] += 1
            row['fresh'] += int(safe_source(chunk.meta, config.projects))
    except Exception as exc:
        logger.warning('Knowledge index status unavailable: %s', type(exc).__name__)
        index_available = False
        warnings.append('Index status is unavailable. Source files can still be listed; check RAG configuration.')
    discovered, projects = [], []
    for name in sorted(allowed):
        root = Path(config.projects[name])
        entries = []
        if root.is_dir():
            for path in files(root, config.max_file_bytes, config.project_extensions.get(name)):
                relative = str(path.relative_to(root))
                counts = indexed.get((name, relative), {'chunks':0,'fresh':0})
                item = {'project':name,'path':relative,'type':path.suffix.lstrip('.'),
                        'size_bytes':path.stat().st_size,'indexed_chunks':counts['chunks'] if index_available else None,
                        'eligible_chunks':counts['fresh'] if index_available else None,
                        'status':'index_unavailable' if not index_available else 'indexed' if counts['fresh'] else 'stale' if counts['chunks'] else 'not_indexed'}
                entries.append(item)
                if name in selected and q.casefold() in relative.casefold():
                    discovered.append(item)
        projects.append({'project':name,'available':root.is_dir(),'files':len(entries),
                         'indexed_files':sum(item['status']=='indexed' for item in entries) if index_available else None,
                         'chunks':sum(item['indexed_chunks'] or 0 for item in entries) if index_available else None})
    discovered.sort(key=lambda item:(item['project'],item['path']))
    pages = max(1, (len(discovered)+page_size-1)//page_size)
    page = min(page,pages)
    return {'index_available':index_available,'projects':projects,'files':discovered[(page-1)*page_size:page*page_size],
            'total':len(discovered),'page':page,'page_size':page_size,'pages':pages,'warnings':warnings,
            'index_command':'.venv/bin/python -m cli.rag_cli index',
            'notice':'Only the configured source folders are indexed for knowledge chat. Uploaded files join their configured category after indexing. Emails, Teams messages and credentials are not automatically indexed.'}


@router.post('/knowledge/ask')
def knowledge_ask(payload: KnowledgeQuestion):
    from rag.answering import answer_question
    return answer_question(payload.question, [m.model_dump() for m in payload.history],
                           projects=[payload.project] if payload.project else None)


def dependency_available(module):
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


@router.get('/integrations/status')
def integrations_status():
    return {'integrations':[
        {'provider':'gmail','name':'Gmail','configured':(SECRETS_DIR/'gmail_credentials.json').is_file(),
         'token_cached':(SECRETS_DIR/'gmail_token.json').is_file(),
         'dependencies_available':all(dependency_available(name) for name in ['google_auth_oauthlib','googleapiclient','google.oauth2']),
         'sign_in_command':'.venv/bin/python -m integrations.gmail_tools',
         'guide':'docs/GMAIL_SETUP.md'},
        {'provider':'teams','name':'Microsoft Teams','configured':(SECRETS_DIR/'teams_config.json').is_file(),
         'token_cached':(SECRETS_DIR/'teams_token.json').is_file(),
         'dependencies_available':dependency_available('msal'),
         'sign_in_command':'.venv/bin/python -m integrations.teams_tools',
         'guide':'docs/TEAMS_SETUP.md'}],
        'notice':'Cached credentials are not proof of a valid connection. Validate checks provider access; sign-in uses the existing local delegated OAuth flow. No messages are sent by status or validation.'}


@router.post('/integrations/{provider}/validate')
def validate_connection(provider: Literal['gmail','teams']):
    try:
        if provider=='gmail':
            from integrations.gmail_tools import gmail_service
            profile = gmail_service(interactive=False).users().getProfile(userId='me').execute()
            account = profile.get('emailAddress','')
        else:
            from integrations.teams_tools import graph_request
            graph_request('GET','/me/chats',params={'$top':1})
            account = ''
        return {'provider':provider,'connected':True,'account':account}
    except Exception as exc:
        logger.warning('Provider validation failed (%s): %s',provider,type(exc).__name__)
        return {'provider':provider,'connected':False,'error':'Provider access could not be verified. Complete local sign-in, check consent/permissions and retry validation.'}


@router.get('/agent/status')
def agent_status():
    try:
        return live_tools().status()
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning('MCP connection failed: %s',type(exc).__name__)
        raise HTTPException(503,'MCP connection failed. Check optional dependencies and the server logs.') from exc


@router.post('/agent/ask')
def agent_ask(payload: LiveQuestion):
    if not payload.question.strip():
        raise ValueError('Enter a question.')
    try:
        return live_tools().sessions.ask(payload.question.strip(),payload.conversation_id)
    except TimeoutError as exc:
        raise HTTPException(504,str(exc)) from exc


@router.post('/agent/approve')
def agent_approve(payload: Approval):
    try:
        return live_tools().sessions.approve(payload.conversation_id,payload.action_id,payload.approved)
    except TimeoutError as exc:
        raise HTTPException(504,str(exc)) from exc


@router.post('/agent/reset')
def agent_reset(payload: Reset):
    return live_tools().sessions.reset(payload.conversation_id)
