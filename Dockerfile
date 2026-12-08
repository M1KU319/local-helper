FROM python:3.13-slim

WORKDIR /app
COPY pyproject.toml ./
COPY local_helper ./local_helper
COPY collectors ./collectors
RUN pip install --no-cache-dir .

EXPOSE 8080
CMD ["uvicorn", "--factory", "local_helper.api:create_app", "--host", "0.0.0.0", "--port", "8080"]
