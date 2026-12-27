#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$0")/dev-common.sh"
status=0
for service in frontend backend; do
    stop_service "$service" || status=1
done
exit "$status"
