# Written by loopgen from loopgen/template/Dockerfile.
FROM python:3.14-slim
WORKDIR /srv
RUN useradd --create-home --uid 10001 appuser
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
RUN chmod -R a+rX,go-w app
ENV PYTHONUNBUFFERED=1 PORT=8080
USER appuser
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn app.main:app --host ${HOST:-0.0.0.0} --port $PORT"]
