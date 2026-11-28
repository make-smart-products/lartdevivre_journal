FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
WORKDIR /app
COPY cloud/publish.py cloud/modern.py cloud/render_job.py ./cloud/
COPY cloud/queue/ ./cloud/queue/
USER 65532:65532
CMD ["python", "-m", "cloud.render_job"]
