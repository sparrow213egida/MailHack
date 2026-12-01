FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MAILHACK_BEHIND_GATEWAY=1 \
    AUTH_COOKIE_SECURE=1 \
    HOME=/home/postal

RUN apt-get update \
    && apt-get install -y --no-install-recommends nginx gosu tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --user-group --create-home postal

WORKDIR /app
COPY requirements.txt .
COPY amvera/requirements.txt amvera-requirements.txt
RUN python -m pip install --no-cache-dir --timeout 30 --index-url https://pypi.org/simple \
    -r requirements.txt -r amvera-requirements.txt
COPY src/ .
COPY dashboard-proxy.conf /etc/nginx/mailhack.conf
COPY amvera/nginx.conf /etc/nginx/mailhack-main.conf
COPY amvera/start.sh /opt/mailhack/start.sh
COPY amvera/bootstrap.py /app/amvera_bootstrap.py

# Flask and Streamlit share the container's loopback interface on Amvera.
RUN sed -i -e '/^resolver /d' -e '/^resolver_timeout /d' \
      -e 's/server web:8000 resolve;/server 127.0.0.1:8001;/' \
      -e 's/server dashboard:8501 resolve;/server 127.0.0.1:8501;/' /etc/nginx/mailhack.conf \
    && sed -i 's/\r$//' /opt/mailhack/start.sh \
    && chmod 755 /opt/mailhack/start.sh \
    && gosu postal nginx -t -c /etc/nginx/mailhack-main.conf \
    && rm -f /tmp/mailhack-nginx-access.log

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=4s --start-period=30s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).close()"]
ENTRYPOINT ["tini", "--"]
CMD ["/opt/mailhack/start.sh"]
