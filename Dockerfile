FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl git \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src
COPY scripts ./scripts
COPY data ./data
COPY docs ./docs

RUN pip install --upgrade pip \
    && pip install -e .

EXPOSE 8010

CMD ["uvicorn", "credit_review.api:app", "--host", "0.0.0.0", "--port", "8010"]
