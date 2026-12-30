import re
import json
import psycopg2
from agent_framework.model_graph import chat as graph_chat
from rag.config import load_config

# ---- settings ----
from integrations.db_config import database_settings
_DB=database_settings()
DB_HOST,DB_PORT,DB_NAME,DB_USER,DB_PASSWORD=(_DB[key] for key in ('host','port','dbname','user','password'))
SCHEMA = "public"          # change if your tables are in another schema
CHAT_MODEL = load_config().general_model
MAX_ROWS = 50
MAX_RESULT_CHARS = 6000
# ------------------



def get_schema_text(cur, schema):
    cur.execute("""
        SELECT c.table_name, c.column_name, c.data_type
        FROM information_schema.columns c
        JOIN information_schema.tables t
          ON t.table_schema = c.table_schema AND t.table_name = c.table_name
        WHERE c.table_schema = %s AND t.table_type = 'BASE TABLE'
        ORDER BY c.table_name, c.ordinal_position
    """, (schema,))
    tables = {}
    for table, col, dtype in cur.fetchall():
        tables.setdefault(table, []).append(f"{col} {dtype}")

    cur.execute("""
        SELECT tc.table_name, kcu.column_name, ccu.table_name, ccu.column_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
        JOIN information_schema.constraint_column_usage ccu
          ON ccu.constraint_name = tc.constraint_name AND ccu.table_schema = tc.table_schema
        WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = %s
    """, (schema,))
    fks = cur.fetchall()

    lines = [f"Table {schema}.{t}({', '.join(cols)})" for t, cols in tables.items()]
    lines += [f"Foreign key: {a}.{b} -> {c}.{d}" for a, b, c, d in fks]
    return "\n".join(lines), len(tables)



FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|grant|revoke|copy|vacuum|merge|lock)\b",
    re.I,
)


def is_safe(sql):
    from rag.sql_policy import is_readonly
    return is_readonly(sql)


def clean_sql(text):
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, re.S | re.I)
    sql = m.group(1) if m else text
    return sql.strip().rstrip(";").strip()


def chat(messages):
    r = graph_chat(model=CHAT_MODEL, messages=messages, options={"temperature": 0, "num_ctx": 8192})
    return r["message"]["content"]


def main():
    from agent_framework.sql_graph import build_sql_graph
    try:
        conn = psycopg2.connect(
            host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
            user=DB_USER, password=DB_PASSWORD,
            options="-c statement_timeout=10000",
        )
    except Exception as e:
        raise SystemExit(f"Could not connect: {e}")

    conn.set_session(readonly=True, autocommit=True)   # nothing can be changed
    cur = conn.cursor()
    schema_text, table_count = get_schema_text(cur, SCHEMA)
    if table_count == 0:
        raise SystemExit(f"No tables found in schema '{SCHEMA}'. Change SCHEMA at the top of the file.")

    print(f"Connected to '{DB_NAME}'. Found {table_count} tables in schema '{SCHEMA}'.")
    print("Ask questions in plain English ('exit' to quit, 'schema' to see tables).\n")

    SQL_SYSTEM = (
        "You are a PostgreSQL expert. Using ONLY the tables and columns below, write ONE read-only "
        "SELECT query that answers the user's question. Return only the SQL, no explanation. "
        f"Add LIMIT {MAX_ROWS} unless the query is an aggregate.\n\nSchema:\n{schema_text}"
    )

    def execute(sql):
        cur.execute(sql)
        return {"columns":[d[0] for d in cur.description], "rows":cur.fetchmany(MAX_ROWS)}

    def summarize(question, sql, result):
        data = json.dumps(result, default=str)[:MAX_RESULT_CHARS]
        return chat([
            {"role":"system", "content":"Answer using only the query result. If empty, say no records were found. Be concise."},
            {"role":"user", "content":f"Question: {question}\nSQL used: {sql}\nResult (JSON): {data}"}])

    graph = build_sql_graph(chat, clean_sql, is_safe, execute, summarize)
    try:
        while True:
            question = input("You: ").strip()
            if question.lower() in ("exit", "quit"):
                break
            if not question:
                continue
            if question.lower() == "schema":
                print(schema_text + "\n")
                continue
            result = graph.invoke({"question":question, "attempts":0, "messages":[
                {"role":"system","content":SQL_SYSTEM},{"role":"user","content":question}]})
            if result.get("blocked"):
                print(f"Blocked: the generated query was not a single read-only SELECT.\n  {result['sql']}\n")
            elif result.get("error"):
                print("Could not produce a working query. Try rephrasing, or type 'schema'.\n")
            else:
                print(f"(SQL: {result['sql']})\n({len(result['result']['rows'])} row(s) returned)\n")
                print("AI: " + result['answer'] + "\n")
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
