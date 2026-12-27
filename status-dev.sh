#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$0")/dev-common.sh"
load_dev_config
status=0
for service in backend frontend; do
    url="$BACKEND_URL"
    if [[ "$service" == frontend ]]; then url="$FRONTEND_URL"; fi
    if healthy "$service"; then
        echo "$service 运行中 (PID $(read_pid "$service")) $url"
    else
        echo "$service 未运行或健康检查失败 $url"
        status=1
    fi
done
exit "$status"
