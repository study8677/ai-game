#!/usr/bin/env bash
# Shared by the three development entry points. Only parse shell-owned settings.
set -euo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd -- "$PROJECT_ROOT"
VITE="$PROJECT_ROOT/frontend/node_modules/vite/bin/vite.js"
RUN="$PROJECT_ROOT/.run"

load_dev_config() {
    local file line key value port
    for file in .env config.env; do
        [[ -f "$file" ]] || continue
        while IFS= read -r line || [[ -n "$line" ]]; do
            line="${line%$'\r'}"
            [[ "$line" =~ ^[[:space:]]*(BACKEND_HOST|BACKEND_PORT|FRONTEND_PORT|STARTUP_TIMEOUT)[[:space:]]*=(.*)$ ]] || continue
            key="${BASH_REMATCH[1]}"
            value="${BASH_REMATCH[2]}"
            [[ -z "${!key+x}" ]] || continue
            value="${value%%#*}"
            value="${value#"${value%%[![:space:]]*}"}"
            value="${value%"${value##*[![:space:]]}"}"
            if [[ "$value" == \"*\" || "$value" == \'*\' ]]; then
                value="${value:1:${#value}-2}"
            fi
            export "$key=$value"
        done < "$file"
    done
    export BACKEND_PORT="${BACKEND_PORT:-8000}" FRONTEND_PORT="${FRONTEND_PORT:-5173}"
    BACKEND_HOST="${BACKEND_HOST:-127.0.0.1}"
    STARTUP_TIMEOUT="${STARTUP_TIMEOUT:-30}"
    for port in "$BACKEND_PORT" "$FRONTEND_PORT"; do
        if [[ ! "$port" =~ ^[1-9][0-9]{0,4}$ ]] || ((port > 65535)); then
            echo "无效端口" >&2
            return 1
        fi
    done
    if [[ "$BACKEND_PORT" == "$FRONTEND_PORT" || ! "$STARTUP_TIMEOUT" =~ ^[1-9][0-9]{0,3}$ ||
          ! "$BACKEND_HOST" =~ ^[a-zA-Z0-9.-]+$ ]]; then
        echo "请检查端口、主机和启动超时配置" >&2
        return 1
    fi
    PROBE_HOST="$BACKEND_HOST"
    if [[ "$BACKEND_HOST" == 0.0.0.0 ]]; then PROBE_HOST=127.0.0.1; fi
    readonly BACKEND_URL="http://$PROBE_HOST:$BACKEND_PORT/health"
    readonly FRONTEND_URL="http://127.0.0.1:$FRONTEND_PORT/"
}

read_pid() {
    local file="$RUN/$1.pid" pid
    [[ -f "$file" && ! -L "$file" ]] || return 1
    pid="$(<"$file")"
    [[ "$pid" =~ ^[1-9][0-9]{0,8}$ && "$pid" != 1 ]] || return 1
    printf '%s\n' "$pid"
}

owns_process() {
    local service="$1" pid="$2" cmd port="${3:-}" executable
    cmd="$(ps -ww -p "$pid" -o args= 2>/dev/null)" || return 1
    if [[ -r "/proc/$pid/cmdline" ]]; then
        IFS= read -r -d '' executable < "/proc/$pid/cmdline" || return 1
    else
        executable="${cmd%% *}"
    fi
    case "$service" in
        backend)
            [[ "${executable##*/}" == python &&
               "$cmd" == "$executable -m uvicorn backend.app:app --app-dir $PROJECT_ROOT --host "*" --port "*" --no-access-log" &&
               ( -z "$port" || "$cmd" == *" --port $port --no-access-log" ) ]] ;;
        frontend)
            [[ "${executable##*/}" == node &&
               "$cmd" == "$executable $VITE --host 127.0.0.1 --port "*" --strictPort" &&
               ( -z "$port" || "$cmd" == *" --port $port --strictPort" ) ]] ;;
        *) return 1 ;;
    esac
}

healthy() {
    local service="$1" url="$BACKEND_URL" pid port="$BACKEND_PORT" response
    if [[ "$service" == frontend ]]; then
        port="$FRONTEND_PORT"
        url="$FRONTEND_URL"
    fi
    pid="$(read_pid "$service")" || return 1
    owns_process "$service" "$pid" "$port" || return 1
    response="$(curl --noproxy '*' -fs --max-time 2 "$url")" || return 1
    if [[ "$service" == backend && "$response" == *'"configured":false'* ]]; then
        echo "后端尚未配置 DEEPSEEK_API_KEY，生成服务不可用" >&2
    fi
}

stop_service() {
    local service="$1" pid attempt
    [[ -e "$RUN/$service.pid" ]] || return 0
    if ! pid="$(read_pid "$service")"; then
        echo "$service PID 文件无效，拒绝停止" >&2
        return 1
    fi
    if owns_process "$service" "$pid"; then
        kill -TERM "$pid" 2>/dev/null || true
        for ((attempt=0; attempt<50; attempt++)); do
            owns_process "$service" "$pid" || break
            sleep 0.1
        done
        if owns_process "$service" "$pid"; then
            echo "$service 停止超时 (PID $pid)" >&2
            return 1
        fi
        echo "$service 已停止 (PID $pid)"
    elif kill -0 "$pid" 2>/dev/null; then
        echo "$service PID $pid 不属于本项目，拒绝停止" >&2
        return 1
    fi
    rm -f -- "$RUN/$service.pid"
}
