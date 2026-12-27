#!/bin/sh
# Dumps the database, proves the dump is readable, encrypts it and uploads it to the backup bucket.
# Keeps daily copies for RETAIN_DAYS (default 35) and the copy from the 1st of each month for a year.
# Never prints the passphrase or keys. Exits non-zero on any failure, so Railway marks the run failed.
set -eu

: "${DATABASE_URL:?DATABASE_URL is not set}"
: "${BACKUP_PASSPHRASE:?BACKUP_PASSPHRASE is not set}"
: "${S3_BUCKET:?S3_BUCKET is not set}"
: "${S3_ENDPOINT:?S3_ENDPOINT is not set}"
: "${S3_ACCESS_KEY_ID:?S3_ACCESS_KEY_ID is not set}"
: "${S3_SECRET_ACCESS_KEY:?S3_SECRET_ACCESS_KEY is not set}"
RETAIN_DAYS="${RETAIN_DAYS:-35}"

export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY_ID"
export AWS_SECRET_ACCESS_KEY="$S3_SECRET_ACCESS_KEY"
export AWS_DEFAULT_REGION="${S3_REGION:-auto}"
aws configure set default.s3.addressing_style virtual
S3="aws s3 --endpoint-url $S3_ENDPOINT --only-show-errors"
LS="aws s3 ls --endpoint-url $S3_ENDPOINT"   # ls takes no --only-show-errors

STAMP=$(date -u +%Y-%m-%dT%H%MZ)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

echo "backup: dumping database"
pg_dump --format=custom --compress=6 --no-owner --no-acl --dbname="$DATABASE_URL" --file="$WORK/db.dump"
TABLES=$(pg_restore --list "$WORK/db.dump" | grep -c " TABLE DATA " || true)
[ "$TABLES" -gt 0 ] || { echo "backup: dump has no table data, refusing to upload" >&2; exit 1; }
echo "backup: dump ok, $(wc -c < "$WORK/db.dump") bytes, $TABLES tables"

printf '%s' "$BACKUP_PASSPHRASE" | gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-fd 0 \
  --symmetric --cipher-algo AES256 --output "$WORK/db.dump.gpg" "$WORK/db.dump"

KEY="daily/capitalgoose-$STAMP.dump.gpg"
$S3 cp "$WORK/db.dump.gpg" "s3://$S3_BUCKET/$KEY"
REMOTE=$($LS "s3://$S3_BUCKET/$KEY" | awk '{print $3}')
LOCAL=$(wc -c < "$WORK/db.dump.gpg")
[ "$REMOTE" = "$LOCAL" ] || { echo "backup: uploaded size $REMOTE does not match $LOCAL" >&2; exit 1; }
echo "backup: uploaded $KEY ($LOCAL bytes, encrypted)"

if [ "$(date -u +%d)" = "01" ]; then
  $S3 cp "s3://$S3_BUCKET/$KEY" "s3://$S3_BUCKET/monthly/capitalgoose-$STAMP.dump.gpg"
  echo "backup: kept a monthly copy"
fi

# Retention runs only after a good upload. Names sort by date, so compare names with the cutoff.
prune() {  # folder, days
  CUT="capitalgoose-$(date -u -d "@$(( $(date -u +%s) - $2 * 86400 ))" +%Y-%m-%dT%H%MZ)"
  { $LS "s3://$S3_BUCKET/$1/" || true; } | awk '{print $4}' | while read -r NAME; do
    case "$NAME" in capitalgoose-*.dump.gpg) ;; *) continue ;; esac
    if [ "$NAME" \< "$CUT" ]; then
      $S3 rm "s3://$S3_BUCKET/$1/$NAME" && echo "backup: removed old $1/$NAME"
    fi
  done
}
prune daily "$RETAIN_DAYS"
prune monthly 370
echo "backup: done"
