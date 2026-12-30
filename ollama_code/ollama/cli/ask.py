import ollama
from agent_framework.model_graph import chat as graph_chat

MODEL = "qwen2.5-coder:7b"
def main():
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
        for chunk in graph_chat(model=MODEL, messages=history, stream=True):
            text = chunk["message"]["content"]
            print(text, end="", flush=True)
            answer += text
        print("\n")

        history.append({"role": "assistant", "content": answer})


if __name__ == "__main__":
    main()
