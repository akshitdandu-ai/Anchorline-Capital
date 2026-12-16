FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY app app
COPY web web
RUN useradd -m runner && chown -R runner /srv
USER runner
# web:    uvicorn app.api:create_app --factory --host 0.0.0.0 --port 8000
# worker: python -m app.worker
CMD ["uvicorn", "app.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
