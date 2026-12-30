"""PostgreSQL persistence for local Rating RAG conversations."""
from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
SCHEMA = "rating_rag_app"
_lock = threading.RLock()


def _connection():
    try:
        import psycopg2
        config_path = APP_DIR / "app_config.json"
        config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        return psycopg2.connect(
            host=os.environ.get("RATING_RAG_DB_HOST", config.get("database_host", "localhost")),
            port=int(os.environ.get("RATING_RAG_DB_PORT", config.get("database_port", 5432))),
            dbname=os.environ.get("RATING_RAG_DB_NAME", config.get("database_name", "postgres")),
            user=os.environ.get("RATING_RAG_DB_USER", config.get("database_user", "postgres")),
            password=os.environ.get("RATING_RAG_DB_PASSWORD", config.get("database_password", "")),
            connect_timeout=5,
        )
    except Exception as exc:
        host = os.environ.get("RATING_RAG_DB_HOST", "localhost")
        port = os.environ.get("RATING_RAG_DB_PORT", "5432")
        database = os.environ.get("RATING_RAG_DB_NAME", "postgres")
        raise RuntimeError(
            f"Could not connect to PostgreSQL at {host}:{port}/{database}. Start the PostgreSQL service "
            "and check the local database settings in rating_rag_app/app_config.json."
        ) from exc


def initialize() -> None:
    with _lock:
        connection = _connection()
        try:
            with connection.cursor() as cursor:
                cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{SCHEMA}"')
                cursor.execute(f'''CREATE TABLE IF NOT EXISTS "{SCHEMA}".conversations (
                    id UUID PRIMARY KEY,
                    title VARCHAR(240) NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )''')
                cursor.execute(f'''CREATE TABLE IF NOT EXISTS "{SCHEMA}".messages (
                    id BIGSERIAL PRIMARY KEY,
                    conversation_id UUID NOT NULL REFERENCES "{SCHEMA}".conversations(id) ON DELETE CASCADE,
                    role VARCHAR(20) NOT NULL CHECK (role IN ('user','assistant')),
                    content TEXT NOT NULL,
                    route VARCHAR(20),
                    model VARCHAR(160),
                    sources JSONB NOT NULL DEFAULT '[]'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )''')
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


def append_message(conversation_id: str | None, role: str, content: str,
                   route: str | None = None, model: str | None = None,
                   sources: list[dict] | None = None) -> str:
    if role not in {"user", "assistant"}:
        raise ValueError("Invalid message role")
    with _lock:
        connection = _connection()
        try:
            with connection.cursor() as cursor:
                if conversation_id is None:
                    identifier = uuid.uuid4()
                    title = content.strip().replace("\r", " ").replace("\n", " ")[:120] or "New chat"
                    cursor.execute(
                        f'INSERT INTO "{SCHEMA}".conversations(id,title) VALUES(%s,%s)',
                        (str(identifier), title),
                    )
                else:
                    try:
                        identifier = uuid.UUID(conversation_id)
                    except (ValueError, TypeError, AttributeError) as exc:
                        raise KeyError("Conversation not found") from exc
                    cursor.execute(f'UPDATE "{SCHEMA}".conversations SET updated_at=NOW() WHERE id=%s RETURNING id', (str(identifier),))
                    if cursor.fetchone() is None:
                        raise KeyError("Conversation not found")
                cursor.execute(
                    f'''INSERT INTO "{SCHEMA}".messages(conversation_id,role,content,route,model,sources)
                        VALUES(%s,%s,%s,%s,%s,%s::jsonb)''',
                    (str(identifier), role, content, route, model, json.dumps(sources or [], ensure_ascii=False)),
                )
            connection.commit()
            return str(identifier)
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


def list_conversations(limit: int = 100) -> list[dict]:
    with _lock:
        connection = _connection()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    f'SELECT id,title,created_at,updated_at FROM "{SCHEMA}".conversations ORDER BY updated_at DESC LIMIT %s',
                    (limit,),
                )
                return [{"id": str(row[0]), "title": row[1], "created_at": row[2].isoformat(), "updated_at": row[3].isoformat()} for row in cursor.fetchall()]
        finally:
            connection.close()


def get_conversation(conversation_id: str) -> dict | None:
    try:
        identifier = str(uuid.UUID(conversation_id))
    except (ValueError, TypeError, AttributeError):
        return None
    with _lock:
        connection = _connection()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    f'SELECT id,title,created_at,updated_at FROM "{SCHEMA}".conversations WHERE id=%s',
                    (identifier,),
                )
                row = cursor.fetchone()
                if not row:
                    return None
                conversation = {"id": str(row[0]), "title": row[1], "created_at": row[2].isoformat(), "updated_at": row[3].isoformat()}
                cursor.execute(
                    f'''SELECT role,content,route,model,sources,created_at FROM "{SCHEMA}".messages
                        WHERE conversation_id=%s ORDER BY id''',
                    (identifier,),
                )
                conversation["messages"] = [
                    {"role": item[0], "content": item[1], "route": item[2], "model": item[3],
                     "sources": item[4], "created_at": item[5].isoformat()}
                    for item in cursor.fetchall()
                ]
                return conversation
        finally:
            connection.close()


def delete_conversation(conversation_id: str) -> bool:
    try:
        identifier = str(uuid.UUID(conversation_id))
    except (ValueError, TypeError, AttributeError):
        return False
    with _lock:
        connection = _connection()
        try:
            with connection.cursor() as cursor:
                cursor.execute(f'DELETE FROM "{SCHEMA}".conversations WHERE id=%s RETURNING id', (identifier,))
                deleted = cursor.fetchone() is not None
            connection.commit()
            return deleted
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
