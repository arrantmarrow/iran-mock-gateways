FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY iran_mock ./iran_mock
RUN pip install --no-cache-dir .
EXPOSE 8025
CMD ["iran-mock", "--host", "0.0.0.0", "--port", "8025"]
