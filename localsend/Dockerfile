FROM python:3.13-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends openssl && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir aiohttp==3.14.5 Pillow==13.0.0 pillow-heif==1.9.0
COPY receiver.py panel.html icon.png LocalSend-LICENSE /app/
CMD ["python", "-u", "/app/receiver.py"]
