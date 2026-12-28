FROM python:3.13-slim
WORKDIR /app
RUN pip install --no-cache-dir --only-binary=:all: aiohttp==3.14.5 cryptography==51.0.1
COPY core.py server.py index.html jsQR.js LICENSE.jsQR ./
CMD ["python", "-u", "server.py"]
