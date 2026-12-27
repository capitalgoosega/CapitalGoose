# Nightly database backup for Capital Goose. Runs as its own Railway cron service; see README.md.
# pg_dump must be the same major version as the database (Postgres 18).
FROM postgres:18-alpine
RUN apk add --no-cache aws-cli gnupg coreutils
COPY backup.sh /backup.sh
RUN chmod +x /backup.sh
ENTRYPOINT ["/backup.sh"]
