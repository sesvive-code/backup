# Ratebook Intelligence Dashboard

A local Streamlit dashboard for inspecting Guidewire ratebook XML. XML parsing,
search, comparisons, charts, data quality checks, and findings run locally in
Python/SQLite. Ollama is called only when you click an **Explain with Ollama**
button; it receives that selected item's summary, not its complete table rows.

## Requirements

- Windows, Linux, or macOS with Python 3.10–3.12 recommended. (The current
  `lxml`/Streamlit stack may not yet publish wheels for newer Python versions.)
- No GPU is required. A CPU-only machine is supported.
- To use Explain, install Ollama separately and pull the configured model.

## Install and run on Windows PowerShell

From the workspace root:

```powershell
py -3.12 -m venv .venv312
.\.venv312\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r .\ratebook_dashboard\requirements.txt
ollama pull qwen2.5:3b
```

If Ollama is not already running, start it in another PowerShell window with
`ollama serve`. Then, from the workspace root, start the dashboard:

```powershell
cd C:\Users\Administrator\Documents\be_workspace\ollama
.\.venv312\Scripts\python.exe -m streamlit run .\ratebook_dashboard\app.py
```

Open the local URL Streamlit prints (normally `http://localhost:8501`). The
default scan folder is the workspace's `data\ratebooks`; change it in the
sidebar and click **Re-scan folder**. To configure the default path before
launch, set `$env:RATEBOOK_XML_DIR` in that terminal. The SQLite database is
stored under `ratebook_dashboard\data\ratebooks.sqlite3` by default.

The XML parser and all non-LLM pages work without Ollama. Ollama only needs to
be running when using an Explain button. Model and URL settings live in
`config.py` (or may be overridden with `OLLAMA_HOST`).

## Tests

From workspace root after installing requirements:

```powershell
python -m pytest .\ratebook_dashboard\tests -q
```

The sample fixture is intentionally small and checks that the parser records
one ratebook, one rate table, one row, one routine, factor columns, and their
routine references. The scanner hashes XML files and skips unchanged files on
subsequent runs.

## Notes

- Unknown XML tags are recorded in `parse_warnings`; each parsed file also
  prints its observed tag list to the Streamlit server console.
- For very large datasets, table views are paginated and the dependency graph
  has node caps to keep CPU and memory use predictable.
- Excel export uses `openpyxl`; table rows can also be downloaded as CSV.
