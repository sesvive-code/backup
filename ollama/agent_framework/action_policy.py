"""Trusted UI/CLI grants bound to one exact action; documents/models cannot authorize sends."""
import base64
from contextvars import ContextVar
import functools
import hashlib
import hmac
import inspect
import json
import os
import secrets
import threading
import time

ACTIONS={'send_gmail','send_teams_chat','send_teams_channel','create_teams_channel','email_sql_results','teams_sql_results'}
_PARENT=ContextVar('approved_action',default='')
_USED={}
_LOCK=threading.Lock()
NESTED={'email_sql_results':{'send_gmail'},'teams_sql_results':{'send_teams_chat'}}


def ensure_key():
    os.environ.setdefault('MCP_APPROVAL_KEY',secrets.token_hex(32))


def canonical(arguments):
    return json.dumps(arguments,sort_keys=True,separators=(',',':'),ensure_ascii=False)


def grant(tool,arguments):
    key=os.environ.get('MCP_APPROVAL_KEY')
    if not key:raise PermissionError('Approval authority is not configured')
    raw=canonical({'tool':tool,'args':arguments,'nonce':secrets.token_urlsafe(24),'expires':time.time()+60}).encode()
    encoded=base64.urlsafe_b64encode(raw).decode()
    return encoded+'.'+hmac.new(key.encode(),raw,hashlib.sha256).hexdigest()


def validate(tool,arguments,token):
    try:
        key=os.environ['MCP_APPROVAL_KEY'];encoded,signature=token.split('.',1)
        raw=base64.urlsafe_b64decode(encoded);data=json.loads(raw)
        expected=hmac.new(key.encode(),raw,hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature,expected) or data['expires']<time.time():raise ValueError()
        if data['tool']!=tool or canonical(data['args'])!=canonical(arguments):raise ValueError()
        with _LOCK:
            for nonce,expiry in list(_USED.items()):
                if expiry<time.time():del _USED[nonce]
            if data['nonce'] in _USED:raise ValueError()
            _USED[data['nonce']]=data['expires']
    except (KeyError,ValueError,TypeError,AttributeError):
        raise PermissionError('Explicit trusted user approval is required for this exact action.') from None


def requires_approval(function):
    signature=inspect.signature(function)
    @functools.wraps(function)
    def guarded(*args,**kwargs):
        token=kwargs.pop('approval_token','')
        bound=signature.bind(*args,**kwargs);bound.apply_defaults()
        if function.__name__ not in NESTED.get(_PARENT.get(),set()):
            validate(function.__name__,dict(bound.arguments),token)
        context=_PARENT.set(function.__name__)
        try:return function(*args,**kwargs)
        finally:_PARENT.reset(context)
    guarded.__signature__=signature.replace(parameters=[*signature.parameters.values(),
        inspect.Parameter('approval_token',inspect.Parameter.KEYWORD_ONLY,default='',annotation=str)])
    return guarded
