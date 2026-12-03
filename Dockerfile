# devwatch dans un conteneur Docker (pour un VPS).
# Construire :  docker build -t devwatch .
# Lancer     :  docker run -d --name devwatch --restart unless-stopped --env-file .env \
#                 -v "$(pwd)/data:/app/data" -v "$(pwd)/config.yaml:/app/config.yaml" \
#                 -v "$(pwd)/devs.yaml:/app/devs.yaml" devwatch
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY devwatch ./devwatch
COPY config.yaml devs.yaml ./

# Base de données et logs : à garder hors du conteneur (volume /app/data)
VOLUME ["/app/data"]

# Ne tourne pas en administrateur
RUN useradd --create-home devwatch && mkdir -p /app/data && chown -R devwatch /app
USER devwatch

CMD ["python", "-m", "devwatch", "run"]
