# Ratebook webview

> Legacy interface documentation. For the current app and folder layout, use [README](../../README.md) and [FastAPI setup](../FASTAPI_REACT.md).

From the project folder, with your virtual environment activated:

```sh
python3 -m legacy.ratebook_web
```

Open **http://127.0.0.1:8765** in your browser. Keep the terminal running; press Ctrl+C to stop. If the port is busy, use `python3 -m legacy.ratebook_web --port 8766`.

The interface opens on the **Rating dashboard**, with default-edition table, exported-row and routine counts, edition coverage charts, and a source inventory. The sidebar switches between five screens:

- **Rating dashboard** — inventory metrics from the local XML files. Row totals count directly exported rows, rather than duplicating inherited rows.
- **Ratebook explorer** — choose an edition, search rate tables or calculation routines, and inspect real factor rows or rendered XML calculation steps. Tables that reuse earlier rows identify the source edition and file.
- **Edition comparison** — choose two different editions to see the deterministic table and routine differences without calling Ollama.
- **Migration assessment** — choose a source edition, describe source/target platforms, and refine illustrative effort assumptions. Shows resolved XML scope, a five-phase migration plan, person-day ranges and capacity-derived weeks. Manually confirm discovery prerequisites and download the full assessment as JSON.
- **Assistant** — the existing question and answer workspace, including source context and routine lookup. Conversation remains available while switching screens.

Navigation can be bookmarked using `#dashboard`, `#explorer`, `#compare`, `#migration`, or `#assistant`. The dashboard and explorer work without Ollama. The read-only `/api/explorer?edition=2` and `/api/compare?a=1&b=2` routes use the same local ratebook store and retain the server's host/origin restrictions.

The sidebar lists the XML files, editions and statuses. Ask a question, or choose an example. Answers use the same `ask_ratebook.py` logic as the command line; expand source context to inspect the data used. Follow-up conversation stays in browser memory and is cleared when you reload or start a new chat. No Gmail or Teams actions are exposed through this webview.

Routine-name searches first read routine worksheets from `.xlsx` files in `ratebooks/`. They match the full Code/Name cells even when the tab name is truncated, and display exported instruction rows with workbook, sheet, range and edition. Excel results take priority over Gosu/XML matches; operands abbreviated in the workbook remain abbreviated. No additional dependencies are required.

When there is no Excel match, routine-name searches scan `.gs` and `.gsx` files inside `rating/` and display matching files with line numbers. Set `RATING_DIR` to use another source folder. A match may be a mapping or reference, rather than an implementation. If no source file matches, the XML definition is shown.

Enter a routine code or display name, such as `Collision_PC_RR`, `Collision Coverage`, or `Show code for Collision_PC_RR edition 2`, to display its calculation steps and XML definition directly without Ollama. Searches ignore case and name separators. Without an edition, the active edition is used (or the latest edition if none is active). The XML definition is serialized from the export with namespaces removed; the displayed steps are a readable rendering, not generated Gosu source. The same searches work with `python3 -m core.ask_ratebook ask "Collision_PC_RR"`, and `python3 -m core.ask_ratebook routine "Collision Coverage" --edition 2` displays the definition too.

Ollama must be running with `qwen2.5-coder:7b` installed (or your `OLLAMA_MODEL`). When Ollama is unavailable, the response shows the relevant ratebook source data with a warning. `RATEBOOKS_DIR` and `OLLAMA_HOST` work as in the CLI. Install the shared `requirements.txt` dependencies; question routing now uses LangGraph.

The server listens only on your own computer, serves only the UI files and read-only ratebook APIs and the question API, and does not expose credential files. It is a local development interface, not a hosted multiuser application.

Your existing command-line entry points remain available:

```sh
python3 -m core.ask_ratebook
python3 -m assistant.mcp_agent
```

## Migration assessment

Open `http://127.0.0.1:8765/#migration`. The default scenario is ratebooks to a new rating platform; platform names and versions remain unconfirmed until you enter them. The other scenarios are planning labels and do not silently change productivity assumptions. This feature reads local XML and never calls Ollama or executes a migration. Inputs/checklist remain in memory when switching screens, but reset on page reload. Any changed input clears the old estimate until you recalculate.

The observed scope includes edition tables, resolved rows (including inherited rows), routines, rendered routine lines, and references absent from the selected XML edition. An absent reference may reflect a partial export; discovery must determine the actual dependency. Counts do not establish target compatibility.

Starting effort assumptions are illustrative and editable: 0.5 person-days per table, 1 per routine, 0.5 test days per table/routine, 3 fixed discovery days and 3 fixed UAT/cutover days. Mapping allocates 30% of table effort and 20% of routine effort; conversion gets the remainder. Low effort adds the chosen contingency to the base total; high effort uses 1.75 times low. Displayed phase totals are rounded to two decimals and summed. Calendar weeks divide person-days by team size × productive days per person/week. This assumes divisible work and is not a committed delivery schedule: sequential dependencies, approvals and specialist availability can extend duration. XML excludes policy data migration, integrations, licensing and infrastructure, which require separate assessment.

The discovery status is based on self-reported checklist confirmations, source/target labels and unresolved XML references; it is not an automated readiness score. The JSON export contains inputs, confirmations, source file/edition, observed scope, phase steps and exit criteria, ranges, formula and open questions. `POST /api/assessment` accepts a JSON input object, computes without writing data and retains host/origin protection.
