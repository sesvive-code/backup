FROM node:22-slim AS frontend
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
COPY frontend/public ./public
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_ENV=production
WORKDIR /app
COPY requirements ./requirements
RUN pip install --no-cache-dir -r requirements/production.txt \
    && groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home /app app
COPY project_paths.py ./
COPY backend ./backend
COPY core ./core
COPY assistant ./assistant
COPY integrations ./integrations
COPY rag ./rag
COPY cli ./cli
COPY agent_framework ./agent_framework
COPY data/rating ./data/rating
COPY data/ratebooks ./data/ratebooks
COPY data/demo/ratebooks ./data/demo/ratebooks
COPY --from=frontend /build/dist ./frontend/dist
RUN mkdir -p /app/data/rating_docs /app/data/knowledge /app/data/uploads /app/config /app/data/indexes \
    && chown -R app:app /app/data
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
