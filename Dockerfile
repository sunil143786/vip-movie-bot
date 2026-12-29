FROM python:3.12-slim
WORKDIR /app
COPY requirements-mongo.txt .
RUN pip install --no-cache-dir -r requirements-mongo.txt
COPY fresh_web.py mongo_bot.py fresh_store.py mongo_catalog.py search_filters.py history_index.py index_wizard.py bot.py ./
EXPOSE 8000
CMD ["python", "mongo_bot.py"]
