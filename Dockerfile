FROM python:3.12-slim
WORKDIR /app
ENV DATA_DIR=/app/data PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/backend
COPY backend/pyproject.toml backend/
RUN pip install --no-cache-dir ./backend && mkdir -p /app/data/articles
COPY backend backend
COPY main.py .
VOLUME ["/app/data"]
ENTRYPOINT ["python"]
CMD ["main.py"]
