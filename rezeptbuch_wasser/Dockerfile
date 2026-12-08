# Festes Grundbild (Mehrarchitektur-Abbild, Supervisor ab 2026.04 übergibt BUILD_FROM nicht mehr)
FROM ghcr.io/home-assistant/base-python:3.12-alpine3.22

# Ortszeit im Protokoll (wie Add-on 2 und 3)
RUN apk add --no-cache tzdata
ENV TZ=Europe/Berlin

WORKDIR /app

# Nur Python-Standardbibliothek (T1), requirements.txt bleibt leer
COPY requirements.txt .

COPY app ./app

# Selbsttest beim Bau: Rechnung, Übersetzungen und Datenbank laden
RUN python3 -m app.main --selbsttest

CMD ["python3", "-m", "app.main"]
