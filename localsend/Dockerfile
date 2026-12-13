FROM python:3.13-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends openssl && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir aiohttp==3.14.5
COPY receiver.py panel.html icon.png LocalSend-LICENSE /app/
CMD ["python", "-u", "/app/receiver.py"]
