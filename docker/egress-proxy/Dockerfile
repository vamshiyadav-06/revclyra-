# Outbound (egress) HTTPS proxy for the backend: OUTBOUND_HTTP_PROXY_URL=http://egress-proxy:3128.
# Build context: this folder (docker-compose.prod.yml), not the repository root.
# Production refuses to start without one (backend/app/config.py, SSRF_REQUIRE_PROXY).
# Squid only tunnels HTTPS (CONNECT to port 443) to the hosts in allowed_domains.txt and caches nothing.
#
# Base: the same digest-pinned Debian 13 image as backend/Dockerfile, so no new unverified base image
# is introduced and the layer is shared with the backend build.
FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends squid \
 && rm -rf /var/lib/apt/lists/* \
 && install -d -o proxy -g proxy -m 0750 /var/run/squid /var/log/squid /var/spool/squid

COPY squid.conf /etc/squid/squid.conf
COPY allowed_domains.txt /etc/squid/allowed_domains.txt

# Fail the image build on any configuration error.
RUN squid -k parse -f /etc/squid/squid.conf

# Debian's squid package creates this unprivileged user. Port 3128 needs no capability.
USER proxy
EXPOSE 3128
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import socket,sys; s=socket.create_connection(('127.0.0.1',3128),timeout=3); s.sendall(b'HEAD http://127.0.0.1/ HTTP/1.0'+bytes([13,10,13,10])); sys.exit(0 if s.recv(16).startswith(b'HTTP/') else 1)"

# -N: stay in the foreground (Docker supervises it). -d 1: errors go to the container log.
CMD ["squid", "-N", "-d", "1", "-f", "/etc/squid/squid.conf"]
