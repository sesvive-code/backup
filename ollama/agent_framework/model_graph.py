"""Shared LangGraph model and retrieval workflows for standalone assistants."""
from typing import Any, TypedDict
from langgraph.config import get_stream_writer
from langgraph.graph import START, END, StateGraph


class ModelState(TypedDict, total=False):
    request: dict[str, Any]
    response: Any


def chat(**request):
    """Ollama-compatible response/chunk interface, executed by a LangGraph node."""
    from backend.llm.ollama_manager import OllamaManager
    streaming = bool(request.get('stream'))
    def model(state):
        response = OllamaManager().chat(**state['request'])
        if streaming:
            writer = get_stream_writer()
            for chunk in response:
                writer(chunk)
            return {'response':None}
        return {'response':response}
    builder = StateGraph(ModelState)
    builder.add_node('model',model)
    builder.add_edge(START,'model')
    builder.add_edge('model',END)
    graph = builder.compile()
    if streaming:
        return graph.stream({'request':request}, stream_mode='custom')
    return graph.invoke({'request':request})['response']


class RetrievalState(TypedDict, total=False):
    question: str
    context: str
    answer: str


def retrieval_answer(question, retrieve, respond):
    """Retrieve source context before calling a grounded answer node."""
    builder = StateGraph(RetrievalState)
    builder.add_node('retrieve',lambda state: {'context':retrieve(state['question'])})
    builder.add_node('answer',lambda state: {'answer':respond(state['question'],state['context'])})
    builder.add_edge(START,'retrieve')
    builder.add_edge('retrieve','answer')
    builder.add_edge('answer',END)
    return builder.compile().invoke({'question':question})
