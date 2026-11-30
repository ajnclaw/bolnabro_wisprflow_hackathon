# Shop voice assistant. Starts in demo mode (sample shop, no sign-in) when no
# keys are given -- see README.md and .env.example.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGENT_HOST=0.0.0.0 \
    AGENT_PORT=8000 \
    TZ=Asia/Kolkata

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# The app keeps its SQLite files and logs in its working folder (/app).
RUN useradd --create-home --uid 1000 shop && chown -R shop /app
USER shop

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=4)"

CMD ["python", "agent_server.py"]
