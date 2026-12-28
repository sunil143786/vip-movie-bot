FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends espeak-ng ffmpeg fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py koyeb_deploy.py sponsored_ads.py developer_studio.py group_clone.py vip_welcome.py smart_cache.py database_channels.py vip_reactions.py media_spoilers.py chat_cleanup.py member_plus.py price_settings.py usage_examples.py locale_ui.py operations.py help_catalog.py extras.py movie_posts.py catalogue_details.py vip_features.py clone_setup.py history_index.py search_filters.py index_wizard.py font_styles.py voice_generator.py media_stream.py daily_quota.py mini_app.py mini_app.html mini_app.css mini_app.js web_push.py verification_log.py web_portal.py web_portal.html web_portal.css web_portal.js royal_hero.webp cinema_entry.webp cover_music.webp web_music.html web_music.js web_manifest.json web_sw.js royal_splash_192.png royal_splash_512.png jk_icon_192.png jk_icon_512.png google30b31ce5c2f0cbaa.html group_guard.py force_subscribe.py .
COPY verification_guide.mp4 .
COPY music_library/ ./music_library/
EXPOSE 8000
CMD ["python", "bot.py"]



