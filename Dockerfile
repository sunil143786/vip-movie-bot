FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends espeak-ng ffmpeg fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py vip_welcome.py smart_cache.py database_channels.py vip_reactions.py media_spoilers.py chat_cleanup.py member_plus.py price_settings.py usage_examples.py locale_ui.py operations.py help_catalog.py extras.py movie_posts.py vip_features.py clone_setup.py history_index.py search_filters.py index_wizard.py font_styles.py voice_generator.py ai_photo.py media_stream.py quality_preview.py force_subscribe.py .
EXPOSE 8000
CMD ["python", "bot.py"]

