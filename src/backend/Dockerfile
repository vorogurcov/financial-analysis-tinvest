FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    MPLBACKEND=Agg \
    PATH="/app/.venv/bin:$PATH"

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /bin/

WORKDIR /app

# libgomp1 нужен для OpenMP-колёс scikit-learn / scipy
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# opensource.tbank.ru (индекс t-tech-investments) использует цепочку
# Russian Trusted Root CA -> Russian Trusted Sub CA (2024). Этих корней нет в
# публичных trust store, поэтому добавляем их в системное хранилище образа и
# просим uv проверять TLS по нему (UV_SYSTEM_CERTS) вместо встроенных корней.
# Источники: gu-st.ru (root) и AIA-сертификат CA Issuers из листового сертификата.
COPY docker/certs/russian_trusted_root_ca.crt \
     docker/certs/russian_trusted_sub_ca_2024.crt \
     /usr/local/share/ca-certificates/
RUN update-ca-certificates
ENV UV_SYSTEM_CERTS=1

# Сначала только зависимости — слой переиспользуется при изменении кода
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY README.md ./
COPY tinvest ./tinvest
RUN uv sync --frozen --no-dev

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health').read()"

CMD ["python", "-m", "tinvest.api"]
