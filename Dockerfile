FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 DATOS_DIR=/app/datos TZ=Europe/Madrid
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py feeds.json ./
CMD ["python", "bot.py"]
