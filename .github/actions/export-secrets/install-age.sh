#!/usr/bin/env bash
# Installs age (https://age-encryption.org) from its release tarball, checked
# against its SHA-256, and puts age and age-keygen on the PATH. The
# export-secrets action beside this runs it, and so does the
# export-secrets-test action, by path, as a composite action can't use a local
# action of its own repository when another repository uses it.
set -euo pipefail

AGE_VERSION=v1.3.2
AGE_SHA256=cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10

curl -fsSL -o "$RUNNER_TEMP/age.tar.gz" \
  "https://github.com/FiloSottile/age/releases/download/$AGE_VERSION/age-$AGE_VERSION-linux-amd64.tar.gz"
echo "$AGE_SHA256  $RUNNER_TEMP/age.tar.gz" | sha256sum --check --strict
tar -xzf "$RUNNER_TEMP/age.tar.gz" -C "$RUNNER_TEMP" age/age age/age-keygen
rm "$RUNNER_TEMP/age.tar.gz"
echo "$RUNNER_TEMP/age" >> "$GITHUB_PATH"
