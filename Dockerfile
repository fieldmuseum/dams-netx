FROM python:3.12-slim-bookworm

# Java runs NetXIO, exiftool tags the image files prep_emu_media copies, and tzdata gives
# Central times in the logs
RUN mkdir -p /usr/share/man/man1 \
 && apt-get update \
 && apt-get install -y --no-install-recommends openjdk-17-jre-headless libimage-exiftool-perl tzdata \
 && rm -rf /var/lib/apt/lists/*

ENV TZ=America/Chicago \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# .env holds secrets, so it isn't in the image: mount it at /app/.env. The NetXIO jar, its
# properties files and work folders, and the EMu exports are mounted from the host too.
ENTRYPOINT ["python", "tasks_dams_netx.py"]
CMD []
