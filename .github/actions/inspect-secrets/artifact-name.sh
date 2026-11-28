#!/usr/bin/env bash
# Prints the name of a job's artifact: the prefix given, then the job's name
# ($JOB), then the environment ($ENVIRONMENT) if it isn't empty. The
# environment keeps the name unique when a matrix runs one job for each.
# Percent-encoding keeps it valid, as an artifact's name can't hold some
# characters, such as / or a line break, that an environment's name can, and keeps two
# environments' names apart. The inspect-secrets action beside this runs it,
# and so does the export-secrets action, by path.
set -euo pipefail

name="$1-$JOB"
if [ -n "$ENVIRONMENT" ]; then
  encoded=""
  for ((i = 0; i < ${#ENVIRONMENT}; i++)); do
    c=${ENVIRONMENT:i:1}
    case "$c" in
      [%\"/:\<\>\|*?\\] | $'\r' | $'\n') encoded+=$(printf '%%%02X' "'$c") ;;
      *) encoded+=$c ;;
    esac
  done
  name+="-$encoded"
fi
echo "$name"
