from agent_framework.model_graph import chat as graph_chat
from rag.config import load_config

def main():
    model = load_config().general_model
    history = []

    print("Chat started. Type 'exit' to quit, 'clear' to reset memory.\n")

    while True:
        question = input("You: ").strip()

        if question.lower() in ("exit", "quit"):
            break
        if question.lower() == "clear":
            history = []
            print("Memory cleared.\n")
            continue
        if not question:
            continue

        history.append({"role": "user", "content": question})

        print("AI: ", end="", flush=True)
        answer = ""
        for chunk in graph_chat(model=model, messages=history, stream=True):
            text = chunk["message"]["content"]
            print(text, end="", flush=True)
            answer += text
        print("\n")

        history.append({"role": "assistant", "content": answer})


if __name__ == "__main__":
    main()
