FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py history_index.py search_filters.py index_wizard.py .
EXPOSE 8000
CMD ["python", "bot.py"]

