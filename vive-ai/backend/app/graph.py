from collections import defaultdict

from neo4j import GraphDatabase, READ_ACCESS

from .config import settings
from .database import engine, rows


def driver():
    return GraphDatabase.driver(settings.neo4j_uri, connection_timeout=3, max_transaction_retry_time=3,
                                auth=(settings.neo4j_user, settings.neo4j_password.get_secret_value()))


def edges(conn, ids=None, reverse=False):
    return rows(conn, """
        SELECT DISTINCT s.id AS source,t.id AS target,r.relation,r.certainty,r.target_ref,r.target_kind
        FROM knowledge.references r JOIN knowledge.current_entities s ON s.id=r.source_id
        LEFT JOIN knowledge.current_entities t ON (
            (r.target_kind='symbol_code' AND t.kind='symbol' AND (t.code=r.target_ref OR t.name=r.target_ref))
            OR (r.target_kind='policy_line_code' AND t.kind='policy_line' AND t.code=r.target_ref)
            OR (s.file_id=t.file_id AND s.digest=t.digest
               AND ((r.target_kind=t.kind AND r.target_ref=t.ref)
                    OR (r.target_kind='table_code' AND t.kind='table' AND t.code=r.target_ref
                        AND coalesce(t.location->>'entry','')=coalesce(s.location->>'entry',''))))
        )
        WHERE """ + ("t.id" if reverse else "s.id") + """=ANY(:ids)
        ORDER BY source,target,relation,target_ref LIMIT :limit
    """, ids=ids, limit=settings.graph_max_nodes * 4)


def traverse(conn, entity_id, depth=1, reverse=False):
    visited = {entity_id}
    frontier = [entity_id]
    relationships = []
    unresolved = []
    truncated = False
    for _ in range(min(depth, settings.graph_max_depth)):
        following = []
        batch = edges(conn, frontier, reverse)
        truncated |= len(batch) == settings.graph_max_nodes * 4
        for edge in batch:
            if edge["target"] is None:
                unresolved.append(edge)
                continue
            target = edge["source"] if reverse else edge["target"]
            if target not in visited:
                if len(visited) >= settings.graph_max_nodes:
                    truncated = True
                    continue
                visited.add(target)
                following.append(target)
            relationships.append(edge)
        if not following:
            break
        frontier = following
    entities = rows(conn, """SELECT id,name,code,kind,path,location FROM knowledge.current_entities
        WHERE id=ANY(:ids) ORDER BY id""", ids=list(visited))
    return {"nodes": entities, "edges": relationships, "unresolved": unresolved, "truncated": truncated,
            "cycles": cycles(relationships)}


def cycles(relationships):
    children = defaultdict(set)
    for edge in relationships:
        children[edge["source"]].add(edge["target"])
    active = {}
    completed = set()
    path = []
    found = []

    def visit(node):
        if node in active:
            found.append(path[active[node]:] + [node])
            return
        if node in completed:
            return
        active[node] = len(path)
        path.append(node)
        for target in sorted(children.get(node, ())):
            visit(target)
        path.pop()
        active.pop(node)
        completed.add(node)

    for node in sorted(children):
        visit(node)
    return found


def publish_graph(progress):
    if not settings.graph_rag_enabled:
        raise ValueError("Graph indexing is disabled")
    from .ingestion import index_state
    from uuid import uuid4
    generation = str(uuid4())
    total = 0
    with driver() as graph, graph.session() as session, engine.connect() as conn:
        graph.verify_connectivity()
        session.run("CREATE INDEX sesvive_entity_id IF NOT EXISTS FOR (n:SesviveEntity) ON (n.generation,n.sourceId)").consume()
        last = 0
        while True:
            batch = rows(conn, """SELECT id,name,kind,code FROM knowledge.current_entities
                WHERE id>:last AND kind NOT IN ('row','document') ORDER BY id LIMIT 300""", last=last)
            if not batch:
                break
            last = batch[-1]["id"]
            session.run("""UNWIND $batch AS x MERGE (n:SesviveEntity {generation:$g,sourceId:x.id})
                SET n.name=x.name,n.kind=x.kind,n.code=x.code""", batch=batch, g=generation).consume()
            total += len(batch)
            progress(total)
        last = 0
        while True:
            batch = rows(conn, """SELECT DISTINCT source_id FROM knowledge.references
                WHERE source_id>:last ORDER BY source_id LIMIT 200""", last=last)
            if not batch:
                break
            ids = [r["source_id"] for r in batch]
            last = ids[-1]
            for id_ in ids:
                related = [r for r in edges(conn, [id_]) if r["target"] is not None]
                session.run("""UNWIND $batch AS x
                    MATCH (s:SesviveEntity {generation:$g,sourceId:x.source}),
                          (t:SesviveEntity {generation:$g,sourceId:x.target})
                    MERGE (s)-[:SES_REFERENCE {relation:x.relation,certainty:x.certainty}]->(t)""",
                            batch=related, g=generation).consume()
            progress(total)
    with engine.begin() as conn:
        index_state(conn, "graph", "READY", generation)
    return {"entities": total, "generation": generation}


def neo_candidates(generation, entity_id):
    with driver() as graph, graph.session(default_access_mode=READ_ACCESS) as session:
        result = session.run("""MATCH (s:SesviveEntity {generation:$generation,sourceId:$id})-[:SES_REFERENCE]-(t:SesviveEntity)
            RETURN DISTINCT t.sourceId AS id LIMIT $limit""", generation=generation, id=entity_id,
                             limit=settings.graph_max_nodes)
        return [row["id"] for row in result]
