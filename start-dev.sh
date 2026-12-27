#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$0")/dev-common.sh"
load_dev_config
umask 077
mkdir -p "$RUN" logs
mkdir "$RUN/starting" || { echo "已有启动任务，请检查 .run/starting" >&2; exit 1; }
started=()
# Invoked by the EXIT trap, including interrupted startup.
# shellcheck disable=SC2329
cleanup() {
    local service
    for service in ${started[@]+"${started[@]}"}; do
        stop_service "$service" || true
    done
    rmdir "$RUN/starting"
}
trap 'cleanup' EXIT
trap 'exit 130' INT TERM

for service in backend frontend; do
    if pid="$(read_pid "$service")" && kill -0 "$pid" 2>/dev/null; then
        echo "$service PID $pid 正在运行，请检查 .run/$service.pid" >&2
        exit 1
    fi
    if [[ -L "$RUN/$service.pid" ]]; then exit 1; fi
done
for tool in curl node ps; do
    command -v "$tool" >/dev/null || { echo "缺少 $tool" >&2; exit 1; }
done
if [[ ! -f "$VITE" ]]; then
    command -v npm >/dev/null || { echo "缺少 npm" >&2; exit 1; }
fi
if [[ -x .venv/bin/python ]]; then
    python_bin="$PROJECT_ROOT/.venv/bin/python"
elif [[ -n "${VIRTUAL_ENV:-}" && -x "$VIRTUAL_ENV/bin/python" ]]; then
    python_bin="$VIRTUAL_ENV/bin/python"
else
    command -v python3 >/dev/null || { echo "缺少 python3" >&2; exit 1; }
    python_bin="$PROJECT_ROOT/.venv/bin/python"
    if command -v uv >/dev/null; then
        uv venv --python "$(command -v python3)" .venv
    else
        python3 -m venv .venv
    fi
fi

"$python_bin" - "$BACKEND_HOST" "$BACKEND_PORT" "$FRONTEND_PORT" <<'PY'
import socket
import sys
for host, port in [(sys.argv[1], sys.argv[2]), ("127.0.0.1", sys.argv[3])]:
    try:
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, int(port)))
    except OSError as error:
        sys.exit(f"无法监听 {host}:{port} ({error})")
PY

backend_imports_ok() {
    "$python_bin" -c 'import dotenv, fastapi, html5lib, httpx, openai, pydantic, tree_sitter, tree_sitter_javascript, uvicorn'
}

# Keep the stamp with the selected environment, including an activated external venv.
stamp="${python_bin%/bin/python}/.requirements.sha256"
requirements_hash="$("$python_bin" -c '
import hashlib, pathlib
print(hashlib.sha256(pathlib.Path("backend/requirements.txt").read_bytes()).hexdigest())
')"
if [[ ! -f "$stamp" || "$(<"$stamp")" != "$requirements_hash" ]] || ! backend_imports_ok 2>/dev/null; then
    if command -v uv >/dev/null; then
        uv pip install --python "$python_bin" -r backend/requirements.txt
    else
        "$python_bin" -m pip install -r backend/requirements.txt
    fi
    backend_imports_ok
    printf '%s\n' "$requirements_hash" > "$stamp"
fi
if [[ ! -f "$VITE" ]]; then
    (cd frontend && unset DEEPSEEK_API_KEY && npm ci)
fi

# Launch the actual servers directly, without npm or a reload supervisor.
nohup "$python_bin" -m uvicorn backend.app:app --app-dir "$PROJECT_ROOT" --host "$BACKEND_HOST" \
    --port "$BACKEND_PORT" --no-access-log >logs/backend.log 2>&1 </dev/null &
echo "$!" > "$RUN/backend.pid"
started+=(backend)
(
    cd frontend
    unset DEEPSEEK_API_KEY
    exec nohup node "$VITE" --host 127.0.0.1 --port "$FRONTEND_PORT" --strictPort
) >logs/frontend.log 2>&1 </dev/null &
echo "$!" > "$RUN/frontend.pid"
started+=(frontend)

deadline=$((SECONDS + STARTUP_TIMEOUT))
while ((SECONDS < deadline)); do
    if healthy frontend && healthy backend; then
        echo "后端 $BACKEND_URL"
        echo "前端 $FRONTEND_URL"
        started=()
        exit 0
    fi
    if ! kill -0 "$(read_pid backend)" 2>/dev/null || ! kill -0 "$(read_pid frontend)" 2>/dev/null; then
        break
    fi
    sleep 0.3
done
echo "启动失败或健康检查超时，请检查 logs/ 下的日志" >&2
tail -n 15 logs/backend.log logs/frontend.log >&2
exit 1
