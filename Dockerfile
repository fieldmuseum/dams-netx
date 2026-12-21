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

# NetXIO is NetX's, so it isn't in the repo: the build job downloads it to netxio/ first
COPY netxio/netxio.jar /opt/netxio/netxio.jar

COPY . .

# A run's files (the EMu exports, media for NetXIO, its work folders) go under /work, and
# its logs in /app/data/logs. The run job's user can be any, so both are open to all.
RUN mkdir -p /work /app/data/logs && chmod 1777 /work /app/data/logs

# .env and the NetXIO properties files hold secrets, so they aren't in the image: mount
# .env at /app/.env, and the properties files where .env says they are.
ENTRYPOINT ["python", "tasks_dams_netx.py"]
CMD []
