FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir cryptography
COPY oauth_idp_server.py /app/oauth_idp_server.py

VOLUME ["/app/data"]
EXPOSE 8780

CMD ["python", "-X", "utf8", "/app/oauth_idp_server.py"]
