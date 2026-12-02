FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY homewatch ./homewatch
# fetch models at build time so the container works offline
RUN python -m homewatch.models
ENV PYTHONUNBUFFERED=1
EXPOSE 8080
VOLUME ["/app/data"]
CMD ["python", "-m", "homewatch", "-c", "/app/config.yaml"]
