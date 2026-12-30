FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Run as an ordinary user, not as root.
RUN useradd --system --no-create-home appuser
USER appuser
# gunicorn.conf.py listens on the port Cloud Run gives in $PORT (8080).
CMD ["gunicorn", "main:app"]
