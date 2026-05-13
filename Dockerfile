FROM python:3.11-slim

WORKDIR /app

# System deps (including TA-Lib C library required by the ta-lib Python package)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl gcc libpq-dev wget make && \
    wget -q https://github.com/TA-Lib/ta-lib/releases/download/v0.4.0/ta-lib-0.4.0-src.tar.gz && \
    tar -xzf ta-lib-0.4.0-src.tar.gz && \
    cd ta-lib && ./configure --prefix=/usr && make && make install && \
    cd .. && rm -rf ta-lib ta-lib-0.4.0-src.tar.gz && \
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
