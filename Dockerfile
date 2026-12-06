FROM python:3.12-slim
WORKDIR /app
# memkit (the client and the shared embed()) comes from the starter kit; the service is stdlib-only.
COPY ["engramme-eng-take-home 3/starter-kit/memkit", "/app/memkit"]
COPY service /app/service
COPY takehome.json /app/takehome.json
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PORT=8080 DB_PATH=/data/memkit.db TAKEHOME_CONFIG=/app/takehome.json
EXPOSE 8080
CMD ["python", "-m", "service.app"]
