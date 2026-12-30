"""A single PostgreSQL query AST with no write nodes or unapproved functions."""
import os
import sqlglot
from sqlglot import expressions as exp

FORBIDDEN={'Insert','Update','Delete','Drop','Create','Alter','Merge','Copy','Command','Into','Lock','Transaction','Grant','Revoke','Execute'}
SAFE_FUNCTIONS={'count','sum','avg','min','max','coalesce','nullif','concat','lower','upper','length','substring',
                'trim','round','abs','date_trunc','extract','now','current_date','current_timestamp','cast',
                'row_number','rank','dense_rank','lag','lead','greatest','least','to_char','string_agg','array_agg'}


def is_readonly(query):
    try:
        trees=sqlglot.parse(query,read='postgres')
        if len(trees)!=1 or not isinstance(trees[0],exp.Query):return False
        allowed=SAFE_FUNCTIONS|{s.strip().lower() for s in os.environ.get('SQL_ALLOWED_FUNCTIONS','').split(',') if s.strip()}
        for node in trees[0].walk():
            if type(node).__name__ in FORBIDDEN:return False
            if isinstance(node,exp.Func):
                name=(node.name if isinstance(node,exp.Anonymous) else node.sql_name()).lower()
                if name not in allowed:return False
        return True
    except (sqlglot.errors.ParseError,TypeError):return False
