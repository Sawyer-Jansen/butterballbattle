FROM ghcr.io/home-assistant/base:latest
RUN apk add --no-cache python3 py3-cryptography py3-pillow tzdata
COPY *.py /app/
WORKDIR /app
CMD ["python3", "-u", "/app/bridge.py"]
