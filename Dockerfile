FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p data voice-assets/whisper

RUN python scripts/fetch_voice.py || true

EXPOSE 8000

CMD ["uvicorn", "carline.main:app", "--host", "0.0.0.0", "--port", "8000"]
