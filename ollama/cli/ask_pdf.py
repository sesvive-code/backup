
from agent_framework.model_graph import chat as graph_chat

def main():
    import argparse,os
    parser=argparse.ArgumentParser(description='Ask a local PDF using cited hybrid retrieval')
    parser.add_argument('path',help='Path to the PDF to index and query')
    args=parser.parse_args()
    from pathlib import Path
    from rag.config import load_config
    from rag.service import Service
    from rag.ingestion import sync
    source=Path(args.path).expanduser().resolve()
    config=load_config();config.projects['pdf_document']=str(source.parent)
    model=config.general_model
    service=Service(config)
    # Explicit file use; do not index unrelated private documents in its parent.
    from rag.chunking import chunk_file,VERSION
    from rag.access import permitted
    import hashlib
    if not permitted(source,source.parent):raise SystemExit('PDF path is not permitted')
    before = source.stat()
    chunks=list(chunk_file(source,'pdf_document',source.parent,config.max_chunk_tokens))
    digest=hashlib.sha256(source.read_bytes()).hexdigest()
    stat = source.stat()
    if (before.st_mtime_ns, before.st_size) != (stat.st_mtime_ns, stat.st_size):
        raise SystemExit('PDF changed during indexing; retry with a stable source file')
    for chunk in chunks:
        chunk.meta.update(file_hash=digest, mtime_ns=stat.st_mtime_ns, file_size=stat.st_size, source_root=str(source.parent))
        chunk.finish()
    service.store.replace_file('pdf_document',source.name,digest,VERSION,chunks)
    pdf_text = 'Indexed PDF: '+source.name

    if not pdf_text.strip():
        print("No readable text found in PDF. OCR may be required.")
        return

    print(f"PDF loaded: {source}")
    print(f"Characters extracted: {len(pdf_text)}")
    print("Ask questions about the document.")
    print("Type 'exit' to quit.\n")

    messages = [
        {
            "role": "system",
            "content": (
                "You are a document analysis assistant. "
                "Answer questions using only the supplied PDF. "
                "If information is missing, say it is not mentioned. "
                "Do not invent information."
            )
        },
        {
            "role": "user",
            "content": "The document is indexed; retrieve relevant evidence for each question."
        },
        {
            "role": "assistant",
            "content": "I have received the document. Ask your questions."
        }
    ]

    while True:
        question = input("\nYou: ").strip()

        if question.lower() in ["exit", "quit"]:
            print("Goodbye!")
            break

        if not question:
            continue

        messages.append({
            "role": "user",
            "content": question
        })

        try:
            response = graph_chat(
                model=model,
                messages=[messages[0], {'role':'user','content':service.context(question,{'project':'pdf_document','path':source.name})+'\nQuestion: '+question}],
                options={"num_ctx": 16384}
            )

            answer = response["message"]["content"]
            print(f"\nOllama: {answer}")

            messages.append({
                "role": "assistant",
                "content": answer
            })

        except Exception as e:
            messages.pop()
            print(f"Error: {e}")

if __name__ == "__main__":
    main()
