FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY requirements-mongo.txt .
RUN pip install --no-cache-dir -r requirements-mongo.txt
COPY mongo_group.py mongo_owner.py mongo_reels.py mongo_stream.py mongo_features.py fresh_web.py mongo_bot.py fresh_store.py mongo_catalog.py search_filters.py history_index.py index_wizard.py bot.py ./
EXPOSE 8000
CMD ["python", "mongo_bot.py"]
