"""FastAPI entry point for local game generation."""

import asyncio
import base64
import json
import logging
import os
import time
from collections import deque
from contextlib import aclosing, asynccontextmanager, suppress
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, StringConstraints

if __package__:
    from . import ai_engine as engine
    from .guard import code_guard
else:
    import ai_engine as engine
    from guard import code_guard

deepseek_engine = engine.deepseek_engine
logger = logging.getLogger(__name__)
Prompt = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class GameRequest(BaseModel):
    prompt: Prompt
    stream: bool = True


class GameResponse(BaseModel):
    files: dict[str, str]
    message: str = "游戏生成完成"


class RateLimiter:
    """Per-process sliding window, keyed by the peer address (no forwarded headers)."""

    def __init__(self, limit: int, window: int):
        self.limit = limit
        self.window = window
        self.history: dict[str, deque[float]] = {}

    def reset(self):
        self.history.clear()

    def check(self, peer: str):
        now = time.monotonic()
        cutoff = now - self.window
        if len(self.history) >= 4096 and peer not in self.history:
            self.history = {k: v for k, v in self.history.items() if v[-1] > cutoff}
            if len(self.history) >= 4096:
                raise HTTPException(429, "请求过多，请稍后重试")
        hits = self.history.setdefault(peer, deque())
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= self.limit:
            raise HTTPException(
                429,
                "请求过于频繁，请稍后重试",
                headers={"Retry-After": str(max(1, int(hits[0] - cutoff) + 1))},
            )
        hits.append(now)


def _env_text(name: str, default: str) -> str:
    return os.getenv(name, "").strip() or default


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    return max(minimum, int(_env_text(name, str(default))))


def allowed_origins() -> list[str]:
    port = _env_text("FRONTEND_PORT", "5173")
    default = f"http://localhost:{port},http://127.0.0.1:{port}"
    return [
        s.strip().rstrip("/")
        for s in _env_text("ALLOWED_ORIGINS", default).split(",")
        if s.strip().startswith(("http://", "https://"))
    ]


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.limiter.reset()
    try:
        yield
    finally:
        await deepseek_engine.close()


def _public_error(exc: Exception) -> HTTPException:
    if isinstance(exc, engine.ConfigurationError):
        return HTTPException(503, "生成服务尚未配置")
    if isinstance(exc, engine.ValidationError):
        return HTTPException(400, "生成文件格式、文件名或大小无效")
    if isinstance(exc, engine.GenerationError):
        return HTTPException(502, "生成服务暂时不可用，请稍后重试")
    logger.error("生成失败 (%s)", type(exc).__name__)
    return HTTPException(500, "游戏生成失败")


def _checked_files(files: dict, *, encoded: bool) -> dict[str, str]:
    if encoded:
        if not isinstance(files, dict) or len(files) > engine.MAX_FILES:
            raise engine.ValidationError("文件集无效")
        decoded = {}
        for name, value in files.items():
            if not isinstance(value, str) or len(value) > 4 * ((engine.MAX_FILE_BYTES + 2) // 3):
                raise engine.ValidationError("文件编码无效")
            try:
                decoded[name] = base64.b64decode(value, validate=True).decode("utf-8")
            except ValueError:
                raise engine.ValidationError("文件编码无效") from None
        files = decoded
    engine.validate_files(files)
    safe, reason = code_guard.check_game_files(files)
    if not safe:
        raise HTTPException(400, f"生成的代码未通过安全检查：{reason}")
    return engine.encode_files(files)


def _event(kind: str, **fields) -> str:
    # EventSource.onmessage requires the default event name. The JSON type is the discriminator.
    return "data: " + json.dumps({"type": kind, **fields}, ensure_ascii=False) + "\n\n"


async def _chunks(request: Request, prompt: str):
    """Cancel a pending SDK read even when no more tokens are arriving."""
    async with aclosing(deepseek_engine.generate_game_stream(prompt)) as stream:
        while not await request.is_disconnected():
            pending = asyncio.create_task(anext(stream))
            try:
                while not pending.done():
                    await asyncio.wait({pending}, timeout=0.5)
                    if await request.is_disconnected():
                        return
                yield pending.result()
            except StopAsyncIteration:
                return
            finally:
                if not pending.done():
                    pending.cancel()
                    with suppress(asyncio.CancelledError):
                        await pending
                elif not pending.cancelled():
                    # A disconnect can win the race with a failed upstream read.
                    pending.exception()


async def stream_game_generation(prompt: str, request: Request):
    try:
        if await request.is_disconnected():
            return
        yield _event("progress", message="正在连接生成服务", length=0)
        async with request.app.state.slots, aclosing(_chunks(request, prompt)) as chunks:
            async for chunk in chunks:
                kind = chunk.get("type")
                if kind == "progress":
                    yield _event(
                        "progress", message="正在生成游戏", length=int(chunk.get("accumulated", 0))
                    )
                elif kind == "complete":
                    files = await asyncio.to_thread(
                        _checked_files, chunk.get("files"), encoded=True
                    )
                    break
                elif kind != "file":
                    raise engine.GenerationError()
                # Only the final manifest is authoritative.
            else:
                if await request.is_disconnected():
                    return
                raise engine.GenerationError()
        for name, content in files.items():
            if await request.is_disconnected():
                return
            yield _event("file", name=name, content=content)
        if not await request.is_disconnected():
            yield _event("complete", files=files, fileCount=len(files), message="游戏生成完成")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if not await request.is_disconnected():
            error = exc if isinstance(exc, HTTPException) else _public_error(exc)
            yield _event("error", message=error.detail, code=error.status_code)


async def _generate(request: Request, prompt: str, stream: bool):
    origin = request.headers.get("origin")
    if (origin is not None and origin not in request.app.state.origins) or (
        origin is None and request.headers.get("sec-fetch-site") == "cross-site"
    ):
        raise HTTPException(403, "不允许的请求来源")
    request.app.state.limiter.check(request.client.host if request.client else "unknown")
    # Never log prompt text or the query string, even on validation errors.
    logger.info("生成请求，长度 %d，流式 %s", len(prompt), stream)
    if stream:
        return StreamingResponse(
            stream_game_generation(prompt, request),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
    try:
        async with request.app.state.slots:
            files = await deepseek_engine.generate_game_sync(prompt)
            checked = await asyncio.to_thread(_checked_files, files, encoded=False)
            return GameResponse(files=checked)
    except HTTPException:
        raise
    except Exception as exc:
        raise _public_error(exc) from None


def create_app() -> FastAPI:
    api = FastAPI(title="AI Game Generator", lifespan=lifespan)
    api.state.origins = allowed_origins()
    api.state.limiter = RateLimiter(
        _env_int("RATE_LIMIT_REQUESTS", 10),
        _env_int("RATE_LIMIT_WINDOW_SECONDS", 60),
    )
    api.state.slots = asyncio.Semaphore(_env_int("MAX_CONCURRENT_GENERATIONS", 3))
    api.add_middleware(
        CORSMiddleware,
        allow_origins=api.state.origins,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )

    @api.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "请求参数无效，游戏描述须为 1 到 1000 个字符"}, 422)

    @api.get("/health")
    async def health_check():
        ready = deepseek_engine.configured
        return {"status": "healthy" if ready else "degraded", "configured": ready}

    @api.get("/")
    async def root():
        return {"message": "AI Game Generator API", "docs": "/docs"}

    @api.post("/api/generate", response_model=GameResponse)
    async def generate(request: Request, body: GameRequest):
        return await _generate(request, body.prompt, False)

    @api.post("/api/generate/stream")
    async def generate_stream(request: Request, body: GameRequest):
        return await _generate(request, body.prompt, True)

    @api.post("/generateGame", deprecated=True)
    async def generate_legacy(request: Request, body: GameRequest):
        return await _generate(request, body.prompt, body.stream)

    @api.get("/generateGame", deprecated=True)
    async def generate_get(
        request: Request, prompt: Annotated[Prompt, Query()], stream: bool = True
    ):
        return await _generate(request, prompt, stream)

    return api


app = create_app()


def main():
    import uvicorn

    uvicorn.run(
        app,
        host=_env_text("BACKEND_HOST", "127.0.0.1"),
        port=_env_int("BACKEND_PORT", 8000),
        access_log=False,
    )


if __name__ == "__main__":
    main()
