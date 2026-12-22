# The whole server: API, database access and the web app. Run ONE container per shop or cloud (the live state of the scales is in memory).
FROM python:3.12-slim
WORKDIR /srv/massvision
COPY backend/requirements.txt backend/
RUN pip install --no-cache-dir -r backend/requirements.txt && useradd --create-home app && mkdir /data && chown app /data
COPY backend/app backend/app
COPY web web
COPY firmware/camera/main/model_manifest.json firmware/camera/main/
USER app
ENV MASSVISION_DATA_DIR=/data PORT=8000
WORKDIR /srv/massvision/backend
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:'+os.environ['PORT']+'/api/health',timeout=4)"
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1 --timeout-keep-alive 75"]
