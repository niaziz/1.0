FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOST=0.0.0.0 DATA_DIR=/data
RUN useradd --create-home finder && install -d -o finder -g finder -m 700 /data
WORKDIR /app
COPY finder.py ./
COPY page/ page/
USER finder
VOLUME /data
EXPOSE 8081
HEALTHCHECK --interval=30s --timeout=5s CMD \
    python -c "import socket; socket.create_connection(('127.0.0.1', 8081), 3)"
CMD ["python", "finder.py"]
