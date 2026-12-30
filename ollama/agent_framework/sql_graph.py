"""Read-only SQL generation, validation, execution and bounded correction."""
from typing import Any, TypedDict
from langgraph.graph import START, END, StateGraph


class SQLState(TypedDict, total=False):
    question: str
    messages: list[dict]
    sql: str
    attempts: int
    blocked: bool
    error: str
    result: Any
    answer: str


def build_sql_graph(generate, clean, safe, execute, summarize):
    def make_sql(state):
        return {'sql':clean(generate(state['messages'])), 'attempts':state['attempts'] + 1}
    def validate(state):
        return {'blocked':not safe(state['sql'])}
    def query(state):
        try:
            return {'result':execute(state['sql']), 'error':''}
        except Exception as exc:
            return {'error':str(exc), 'result':None, 'messages':state['messages'] + [
                {'role':'assistant','content':state['sql']},
                {'role':'user','content':f'That query failed: {exc}\nFix it. Return only the SQL.'}]}
    def answer(state):
        return {'answer':summarize(state['question'],state['sql'],state['result'])}
    def after_query(state):
        if not state['error']:
            return 'answer'
        return 'generate' if state['attempts'] < 2 else 'done'
    graph = StateGraph(SQLState)
    for name, node in [('generate',make_sql),('validate',validate),('execute',query),('answer',answer)]:
        graph.add_node(name,node)
    graph.add_edge(START,'generate')
    graph.add_edge('generate','validate')
    graph.add_conditional_edges('validate',lambda state: 'blocked' if state['blocked'] else 'execute',
                                {'blocked':END,'execute':'execute'})
    graph.add_conditional_edges('execute',after_query,{'answer':'answer','generate':'generate','done':END})
    graph.add_edge('answer',END)
    return graph.compile()
