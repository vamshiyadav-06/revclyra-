# Preserve Redis 8.4.8 while refreshing available Alpine security fixes.
FROM redis:8.4.8-alpine@sha256:ff72f74e4f471df79ed920aa8bbc35efe72ff8a1f8acdc50aad5dbb9b14a4034
RUN apk upgrade --no-cache
USER redis
