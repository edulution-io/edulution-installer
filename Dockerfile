FROM python:3.13.18-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

WORKDIR /app

COPY apps/webinstaller-api/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes --no-deps -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY apps/webinstaller-api/app /app
COPY LICENSE /app/LICENSE
COPY apps/public-page/public/download /app/templates
# Handed to the LMN server over SSH, so it runs the installer of this image's version.
COPY edulution-lmninstaller /app/lmninstaller
COPY dist/apps/webinstaller /app/static
COPY apps/webinstaller-api/startup.sh /startup.sh
RUN chmod +x /startup.sh

# Set from the release tag by the release workflow.
ARG INSTALLER_VERSION=dev
ENV INSTALLER_VERSION=$INSTALLER_VERSION

EXPOSE 8000
CMD ["/startup.sh"]
