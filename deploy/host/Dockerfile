FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --disable-pip-version-check --require-hashes --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --create-home automagic
ENV AM_DATA_DIR=/data PYTHONDONTWRITEBYTECODE=1
COPY server/ server/
COPY contracts/ contracts/
COPY web/dist/ web/dist/
USER automagic
CMD ["sh", "-ec", "python -m server.cli migrate && exec uvicorn server.main:app --host 0.0.0.0 --port 8000 --no-access-log --proxy-headers --forwarded-allow-ips='*'"]
