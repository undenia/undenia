#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Publishes one version of the documentation over FTPS (used by
# .github/workflows/docs.yml), then updates versions.json and the root rules.
#
# Usage: publish-ftps.sh <version> <site directory>
# Environment: FTP_HOST, FTP_USER, LFTP_PASSWORD, FTP_ROOT, RUN_ID, and
# FTP_SETTINGS for additional lftp settings (tests).
#
# When the version is already published by this script, only the changed files
# are sent (see upload-plan.mjs). Otherwise the whole site is uploaded next to
# the live one and the directories are swapped.
set -euo pipefail

[ "$#" = 2 ] || { echo "usage: publish-ftps.sh <version> <site>" >&2; exit 2; }
version="$1"
site="$2"
scripts="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ "${version}" =~ ^(next|v[0-9A-Za-z.-]+)$ ]] || { echo "invalid version ${version}" >&2; exit 2; }
for v in FTP_HOST FTP_USER LFTP_PASSWORD FTP_ROOT RUN_ID; do
  [ -n "${!v:-}" ] || { echo "::error::${v} is not set"; exit 1; }
done

settings='set ftp:ssl-force true; set ftp:ssl-protect-data true; set ssl:verify-certificate true; set ftp:passive-mode true; set net:max-retries 10; set net:reconnect-interval-base 5; set net:timeout 60; set cmd:fail-exit true'
# A replaced file is sent under a temporary name, then renamed.
settings="${settings}; set xfer:use-temp-file true; set xfer:temp-file-name .in.*; ${FTP_SETTINGS:-}"
ftp() { lftp -u "${FTP_USER}" --env-password -e "debug -o ${work}/ftp.log 3; ${settings}; cd ${FTP_ROOT}; $1; bye" "ftp://${FTP_HOST}"; }

# lftp only says "max-retries exceeded": shows why the server refused (its 4xx
# and 5xx replies; commands, and so the password, are not shown).
refusals() {
  sed -nE 's/^.*<--- ([45][0-9][0-9][ -].*)$/server: \1/p' "${work}/ftp.log" 2>/dev/null | sort | uniq -c | sort -rn | head -n 5 || true
}

# Repeats an upload until it is complete.
upload() { # <lftp command> <what>
  local attempt
  for attempt in 1 2 3 4 5 6 7 8; do
    rm -f "${work}/ftp.log"
    ftp "$1" && return 0
    refusals
    [ "${attempt}" = 8 ] && break
    echo "::warning::$2: attempt ${attempt} incomplete, resuming"
    sleep "${RETRY_DELAY:-30}"
  done
  echo "::error::$2: still incomplete after 8 attempts, re-run this job"
  return 1
}

work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
ftp "get ${version}/.files.json -o ${work}/published.json" || echo "No file list for ${version}: full upload."
node "${scripts}/upload-plan.mjs" "${work}/published.json" "${site}" "${work}/plan"

if [ "$(cat "${work}/plan/mode")" = incremental ]; then
  plan="${work}/plan"
  upload "put ${plan}/pending.json -o ${version}/.files.json" "File list"
  for part in first pages; do
    [ -n "$(ls -A "${plan}/${part}")" ] || continue
    # --transfer-all: a changed file can have the same size. The plan is a copy:
    # a file leaves it once sent, so that a new attempt sends only the others.
    upload "mirror --reverse --no-perms --transfer-all --Remove-source-files --parallel=2 ${plan}/${part} ${version}" "Upload (${part})"
  done
  [ -s "${plan}/remove.lftp" ] && upload "cd ${version}; source ${plan}/remove.lftp" "Removal of old files"
  upload "put ${site}/.files.json -o ${version}/.files.json" "File list"
else
  # The staging directory is named after this run: re-running the failed job
  # (same run, same files) resumes the upload where it stopped
  # (--ignore-time: only missing or incomplete files are sent).
  staging="_staging-${version}-${RUN_ID}"
  ftp "mkdir -p -f ${staging}"
  upload "mirror --reverse --no-perms --ignore-time --parallel=2 ${site} ${staging}" "Upload"
  ftp "rm -rf _old-${version}; mv ${version} _old-${version}" || true
  ftp "mv ${staging} ${version}"
  # Old version and staging directories left by cancelled runs.
  ftp "rm -rf _old-${version}; rm -rf _staging-${version}; glob -a rm -rf _staging-${version}-*" || true
fi

# The version list and the root rules (/ and /latest/).
mkdir "${work}/root"
ftp "get versions.json -o ${work}/root/current.json" || true
node "${scripts}/versions.mjs" "${work}/root/current.json" "${version}" "${work}/root"
ftp "put ${work}/root/versions.json -o versions.json; put ${work}/root/.htaccess -o .htaccess"
