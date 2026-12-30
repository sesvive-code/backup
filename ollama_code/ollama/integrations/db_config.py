"""Existing DB configuration, moved out of source; environment takes precedence."""
import json
import os
from pathlib import Path
from project_paths import SECRETS_DIR


def database_settings():
    path=SECRETS_DIR / 'database.local.json'
    local=json.loads(path.read_text()) if path.exists() else {}
    defaults={'host':'localhost','port':'5432','dbname':'school_app','user':'postgres'}
    env={'host':'DB_HOST','port':'DB_PORT','dbname':'DB_NAME','user':'DB_USER','password':'DB_PASSWORD'}
    return {key:os.environ.get(name,local.get(key,defaults.get(key,''))) for key,name in env.items()}
