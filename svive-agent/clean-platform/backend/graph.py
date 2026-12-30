import os

from neo4j import GraphDatabase


def graph_context(report, terms, limit=12):
    matched = [key for key in report["entities"] if any(word in key.casefold() for word in terms)]
    if not matched:
        return []
    matched = matched[:limit]
    uri = os.getenv("NEO4J_URI")
    if uri:
        return neo4j_context(uri, report, matched, limit)
    related = set(matched)
    for edge in report["edges"]:
        if edge["source"] in matched or edge["target"] in matched:
            related.update((edge["source"], edge["target"]))
    return [
        {"id": key, "location": report["entities"][key]["location"], "fields": report["entities"][key]["fields"]}
        for key in (matched + sorted(related - set(matched)))[:limit]
    ]


def neo4j_context(uri, report, matched, limit):
    user = os.getenv("NEO4J_USER", "neo4j")
    password = os.environ["NEO4J_PASSWORD"]
    database = os.getenv("NEO4J_DATABASE", "neo4j")
    with GraphDatabase.driver(uri, auth=(user, password)) as driver, driver.session(database=database) as session:
        session.run("""CREATE CONSTRAINT platform_ratebook_entity IF NOT EXISTS
                       FOR (n:PlatformRatebookEntity) REQUIRE (n.snapshot,n.entity) IS UNIQUE""").consume()
        return session.execute_write(project_and_query, report, matched, limit)


def project_and_query(tx, report, matched, limit):
    snapshot = report["digest"]
    nodes = [{"id": key, "location": record["location"]} for key, record in report["entities"].items()]
    tx.run("""UNWIND $nodes AS row
        MERGE (n:PlatformRatebookEntity {snapshot:$snapshot, entity:row.id})
        SET n.location=row.location""", nodes=nodes, snapshot=snapshot).consume()
    tx.run("""UNWIND $edges AS row
        MATCH (a:PlatformRatebookEntity {snapshot:$snapshot, entity:row.source}),
              (b:PlatformRatebookEntity {snapshot:$snapshot, entity:row.target})
        MERGE (a)-[:REFERENCES]->(b)""", edges=report["edges"], snapshot=snapshot).consume()
    ids = [row["id"] for row in tx.run("""UNWIND $matched AS entity
        MATCH (a:PlatformRatebookEntity {snapshot:$snapshot, entity:entity})
        OPTIONAL MATCH (a)-[:REFERENCES]-(b:PlatformRatebookEntity)
        UNWIND [a,b] AS hit
        WITH DISTINCT hit WHERE hit IS NOT NULL
        RETURN hit.entity AS id ORDER BY CASE WHEN hit.entity IN $matched THEN 0 ELSE 1 END, id
        LIMIT $limit""", snapshot=snapshot, matched=matched, limit=limit)]
    return [{"id": key, "location": report["entities"][key]["location"],
             "fields": report["entities"][key]["fields"]} for key in ids]
