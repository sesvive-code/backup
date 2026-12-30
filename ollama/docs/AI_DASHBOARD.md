# Ratebook intelligence

Open **Overview** for paginated catalog analytics or **AI insights** for the selected ratebook. Choose the dataset and ratebook in the workspace; changing either clears the prior brief. Charts show parsed XML counts, resolved rows, and exported routine references, rather than AI predictions.

Generate a brief using a suggested prompt or your own question. `POST /api/insights/ask` resolves `dataset` and `book_id` on the server, assembles bounded selected-book XML evidence, and uses the existing local Ollama model with structured citations. Local-book retrieval is restricted to that book's indexed source file. Demo-book explanations use parsed selected XML evidence. Inherited tables identify their source edition. Large source lists, row samples, and routine excerpts explicitly report truncation in the evidence.

The panel distinguishes generated, evidence-only, and abstained answers. A model outage or unsupported citation produces evidence rather than a fabricated explanation. Citation validation verifies supplied IDs and paragraph coverage; human review is still needed to establish that each claim follows from its evidence. Questions about documents or general rating code belong in Assistant → Rating knowledge.

Run the app with `uvicorn backend.main:app`; build frontend assets with `npm --prefix frontend run build`. Verify the focused contract with `.venv/bin/python -m unittest tests.test_insights tests.test_rag_hardening`.
