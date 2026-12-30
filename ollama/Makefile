PYTHON ?= .venv/bin/python
PORT ?= 8000

.PHONY: install api ui build index test
install:
	$(PYTHON) -m pip install -r requirements/web.txt
api:
	$(PYTHON) -m uvicorn backend.main:app --reload --host 127.0.0.1 --port $(PORT)
ui:
	npm --prefix frontend run dev
build:
	npm --prefix frontend ci
	npm --prefix frontend run build
index:
	$(PYTHON) -m cli.rag_cli index
test:
	$(PYTHON) -m unittest discover -s tests -t .
