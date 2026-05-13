FROM python:3.11-slim

WORKDIR /app

# System deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

# Python deps
COPY pyproject.toml .
RUN pip install --no-cache-dir pip --upgrade && \
    pip install --no-cache-dir .

# Application code
COPY . .

# Non-root user
RUN useradd -m trader && chown -R trader:trader /app
USER trader

EXPOSE 8000 9090

CMD ["python", "-m", "main"]
