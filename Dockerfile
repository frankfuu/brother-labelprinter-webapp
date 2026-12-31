FROM python:3.13-slim AS deps
# fonts-noto-cjk contains Noto Sans CJK Regular/Bold, including the Traditional Chinese (TC) faces.
# fonts-symbola supplies the symbols and emoji that Noto CJK lacks, as plain black shapes.
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-noto-cjk fonts-symbola \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

FROM deps AS test
RUN pip install --no-cache-dir --root-user-action=ignore pytest
COPY app app
COPY tests tests
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]

FROM deps AS final
COPY app app
USER nobody
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
# One worker process, so the print lock in printer.py covers every request.
CMD ["gunicorn", "-b", "0.0.0.0:8000", "-w", "1", "--threads", "8", "--worker-tmp-dir", "/dev/shm", "--no-control-socket", "app.main:app"]
