"""Deterministic source routing followed by optional ratebook explanation."""
from typing import TypedDict
from langgraph.graph import START, END, StateGraph


class RatebookState(TypedDict, total=False):
    question: str
    context: str
    answer: str
    resolved: bool


def build_ratebook_graph(api, store, history=None, model=None, host=None, return_context=False):
    def retrieve(state):
        question = state['question']
        if not return_context:
            workbook = api.workbook_routine_search(store.directory,question)
            if workbook:
                return {'answer':api.workbook_routine_answer(workbook),'resolved':True}
            source = api.rating_source_search(store,question)
            if source:
                return {'answer':api.rating_source_answer(source),'resolved':True}
            routines = api.routine_search(store,question)
            if routines:
                return {'answer':api.routine_search_answer(routines),'resolved':True}
        context = api.build_context(store,question)
        return {'context':context,'answer':context if return_context else '', 'resolved':return_context}

    def explain(state):
        context = state['context']
        messages = [{'role':'system','content':api.SYSTEM_PROMPT + '\n\nCONTEXT:\n' + context}]
        messages.extend({'role':m['role'],'content':m['content']} for m in (history or [])[-6:]
                        if m.get('role') in ('user','assistant'))
        messages.append({'role':'user','content':state['question']})
        try:
            answer = api.call_ollama(messages,model=model or api.DEFAULT_MODEL,host=host or api.DEFAULT_HOST)
        except api.RatebookError as exc:
            answer = f'[LLM unavailable: {exc}]\n\nRelevant ratebook data I found for your question:\n\n{context}'
        return {'answer':answer}

    graph = StateGraph(RatebookState)
    graph.add_node('retrieve',retrieve)
    graph.add_node('explain',explain)
    graph.add_edge(START,'retrieve')
    graph.add_conditional_edges('retrieve',lambda state: 'done' if state['resolved'] else 'explain',
                                {'done':END,'explain':'explain'})
    graph.add_edge('explain',END)
    return graph.compile()
