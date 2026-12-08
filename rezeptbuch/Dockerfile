# Festes Grundbild (Mehrarchitektur-Abbild, Supervisor ab 2026.04 übergibt BUILD_FROM nicht mehr)
FROM ghcr.io/home-assistant/base-python:3.12-alpine3.22

# Ortszeit im Protokoll (Standard Europe/Berlin, Befund B1)
RUN apk add --no-cache tzdata
ENV TZ=Europe/Berlin

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# Datenbank und Einstellungen liegen in /data (wird von HA gesichert)
CMD ["python3", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8099"]
