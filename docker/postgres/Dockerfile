# Preserve PostgreSQL 16 and pgvector 0.8.7, refreshing distribution security fixes.
# No database files or initialization commands run during this build.
FROM pgvector/pgvector:0.8.7-pg16@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && rm /usr/local/bin/gosu
# PGDATA already belongs to this built-in user. Root privilege switching is
# unnecessary; existing volumes must retain their original postgres ownership.
USER postgres
