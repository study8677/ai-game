# 🎮 AI Game Generator

用中文描述一个游戏，DeepSeek 生成 HTML5 代码。通过检查后，可以在浏览器里试玩、用 Monaco 逐个查看源文件，或下载 ZIP。生成时间取决于模型、网络和代码长度。

## 快速开始

需要 Python 3.10+、Node.js 20 和 npm。开发脚本使用 Bash、curl 和 ps。首次安装依赖需要联网，实际生成还需要 DeepSeek API 密钥。

```bash
git clone https://github.com/study8677/ai-game.git
cd ai-game
cp config.env.example config.env
```

在仓库根目录的 `config.env` 中填写 `DEEPSEEK_API_KEY`。已有配置时请保留原文件。不要提交真实密钥，也不要把密钥放进以 `VITE_` 开头的变量。

```bash
./start-dev.sh
./status-dev.sh
```

打开 [游戏生成器](http://127.0.0.1:5173/)，输入 1 到 1000 个字符的描述，例如“做一个躲避陨石的游戏，方向键移动飞船，每坚持一秒得一分”。默认开启流式进度，点击“停止生成”即可取消当前请求。生成完成后可切换“游戏预览”和“查看代码”。返回预览会重新启动游戏。

| 服务 | 默认地址 |
| --- | --- |
| Vue / Vite | http://127.0.0.1:5173 |
| FastAPI | http://127.0.0.1:8000 |
| 健康检查 | http://127.0.0.1:8000/health |
| API 文档 | http://127.0.0.1:8000/docs |

结束开发时在仓库根目录运行 `./stop-dev.sh`。

### 启动、状态和停止

- `./start-dev.sh` 优先使用仓库的 `.venv`，其次使用已激活的虚拟环境，找不到时创建 `.venv`。脚本检查端口，安装后端运行依赖，在缺少 Vite 时安装前端依赖，然后启动两项服务并等待健康检查。日志在 `logs/backend.log` 和 `logs/frontend.log`。
- `./status-dev.sh` 检查项目 PID 和 HTTP 响应。任一服务未运行或检查失败时返回非零退出码。未填密钥时仍能启动，`/health` 返回 `{"status":"degraded","configured":false}`，生成请求会报告服务尚未配置。
- `./stop-dev.sh` 根据 `.run/` 中的 PID 文件和进程命令行验证归属，先停止前端，再停止后端。修改端口前请先停止服务。

### 配置

以 [config.env.example](config.env.example) 为模板。后端和开发脚本优先使用已有环境变量，其次读取仓库根目录的 `.env` 和 `config.env`。修改后重启服务。

| 变量 | 默认值和作用 |
| --- | --- |
| `DEEPSEEK_API_KEY` / `DEEPSEEK_MODEL` | 密钥默认留空，模型默认 `deepseek-chat` |
| `BACKEND_HOST` / `BACKEND_PORT` | 后端默认监听 `127.0.0.1:8000` |
| `FRONTEND_PORT` | 前端端口默认 `5173` |
| `ALLOWED_ORIGINS` | 允许的浏览器来源，用英文逗号分隔。默认允许前端端口上的 `http://localhost` 和 `http://127.0.0.1` |
| `RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS` | 单个后端进程对每个客户端 IP 默认每 60 秒允许 10 次生成请求 |
| `MAX_CONCURRENT_GENERATIONS` | 每个后端进程最多同时生成 3 次 |
| `STARTUP_TIMEOUT` | 开发脚本等待服务就绪的时间，默认 30 秒 |

Vite 开发服务器将 `/api` 和 `/health` 代理到后端。启动脚本自动传递主机和端口。单独运行 `npm run dev` 时，可用进程环境变量指定 `BACKEND_HOST`、`BACKEND_PORT` 和 `FRONTEND_PORT`，或用 `VITE_API_PROXY_TARGET` 覆盖代理目标。部署 `frontend/dist/` 时配置同源反向代理，或在构建前将 `VITE_API_BASE_URL` 设为后端地址（不含 `/api`），并让后端允许该前端来源。流式路由需关闭代理响应缓冲。

## 生成协议

两个接口都接收 JSON 请求体，路径决定响应模式。

| POST 路径 | 请求示例 | 成功响应 |
| --- | --- | --- |
| `/api/generate/stream` | `{"prompt":"做一个迷宫游戏","stream":true}` | `text/event-stream` |
| `/api/generate` | `{"prompt":"做一个迷宫游戏","stream":false}` | 包含 `files` 和 `message` 的 JSON |

流式响应的每个 SSE 事件在 `data:` 中携带 JSON。前端读取 `type` 区分事件。

- `progress` 提供提示文字 `message` 和累计字节数 `length`。
- `file` 提供文件名 `name` 和内容 `content`。文件内容统一按 UTF-8 编码后转为 Base64。
- `complete` 提供完整的 `files` 映射、`fileCount` 和 `message`。前端验证最终清单后才展示结果。
- `error` 提供 `message` 和 `code`。流建立前的 HTTP 错误使用 `detail`。流中断、服务报错或用户取消时不会展示部分文件。

## 预览和下载的安全边界

1. 后端校验所有文件并静态扫描 HTML、CSS 和 JavaScript，检查外链、网络 API、动态执行和危险标签等。只允许同一目录的 `.html`、`.htm`、`.css` 和 `.js` 文件。每次最多 10 个文件，单个文件不超过 256 KiB，合计不超过 1 MiB。
2. 前端接收文件时再次校验文件名，内联同一文件集内的样式表和脚本。预览只在 `sandbox="allow-scripts"`、`referrerpolicy="no-referrer"` 的 `srcdoc` iframe 中运行。沙盒没有 `allow-same-origin`、弹窗、模态框或顶层导航权限。
3. 预览在文档头部注入 CSP，默认拒绝资源加载，仅允许内联脚本和样式、本地数据形式的图片、媒体和字体。`connect-src 'none'` 限制网络连接，`form-action 'none'` 禁止表单提交。宿主页另外设置 `frame-src 'none'`，限制嵌入外部页面。
4. ZIP 打包前再次过滤文件名，拒绝路径、设备名和非法扩展名。**ZIP 内是原始源码，不带预览沙盒和注入的 CSP。** 静态扫描无法证明代码安全，沙盒也不限制 CPU 和内存使用。请先审查源码，再决定是否在隔离环境中运行。

## 本地测试与 CI

在仓库根目录运行以下命令。测试使用模拟生成服务，无需真实 API 密钥。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt -r backend/requirements-dev.txt
ruff check backend
ruff format --check backend
pytest --cov=backend --cov-fail-under=85
```

前端使用 Vitest、happy-dom 和 Vue Test Utils。首次安装或锁文件变化时执行 `npm ci`，已有匹配依赖时可直接运行测试和构建。

```bash
cd frontend
npm ci
npm test
npm run build
cd ..
```

在 `frontend/` 中运行 `npm run test:watch` 可持续监听修改。检查 Shell 脚本需要 ShellCheck。

```bash
git ls-files -z -- '*.sh' | xargs -0 -n1 bash -n
git ls-files -z -- '*.sh' | xargs -0 shellcheck -x
```

[GitHub Actions CI](.github/workflows/ci.yml) 在推送和拉取请求时并行执行后端、前端和脚本检查。后端矩阵覆盖 Python 3.10 和 3.12，覆盖率门槛为 85%。前端使用 Node.js 20，按锁文件安装依赖并运行测试及生产构建。

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
