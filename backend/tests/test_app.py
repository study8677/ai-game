import asyncio
import base64
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException

from backend import app as api
from backend.ai_engine import ConfigurationError, GenerationError, ValidationError, encode_files

FILES = {"index.html": "<canvas>中文🎮</canvas>", "play.js": "draw()"}
REQUEST = {"prompt": "游戏"}
ORIGIN = "http://localhost:5173"


@pytest.fixture
def application(monkeypatch):
    for key in (
        "DEEPSEEK_API_KEY",
        "ALLOWED_ORIGINS",
        "RATE_LIMIT_REQUESTS",
        "FRONTEND_PORT",
        "RATE_LIMIT_WINDOW_SECONDS",
        "MAX_CONCURRENT_GENERATIONS",
    ):
        monkeypatch.delenv(key, raising=False)
    return api.create_app()


@pytest.fixture
async def client(application):
    async with (
        application.router.lifespan_context(application),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application), base_url="http://test"
        ) as session,
    ):
        yield session


@pytest.fixture
def generate(monkeypatch):
    mock = AsyncMock(return_value=FILES)
    monkeypatch.setattr(api.deepseek_engine, "generate_game_sync", mock)
    return mock


def set_stream(monkeypatch, *events):
    async def stream(prompt):
        for event in events:
            if isinstance(event, Exception):
                raise event
            yield event

    monkeypatch.setattr(api.deepseek_engine, "generate_game_stream", stream)


def events(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"
    assert response.text.endswith("\n\n")
    return [
        json.loads(frame.removeprefix("data: ")) for frame in response.text.split("\n\n") if frame
    ]


async def test_health_with_and_without_configuration(client, monkeypatch):
    assert (await client.get("/")).status_code == 200
    assert (await client.get("/health")).json() == {"status": "degraded", "configured": False}
    assert (await client.post("/api/generate", json=REQUEST)).status_code == 503
    monkeypatch.setenv("DEEPSEEK_API_KEY", "never-expose")
    assert (await client.get("/health")).json() == {"status": "healthy", "configured": True}


@pytest.mark.parametrize("empty", ["", "  "])
async def test_empty_numeric_environment(monkeypatch, empty):
    for key in (
        "BACKEND_PORT",
        "RATE_LIMIT_REQUESTS",
        "RATE_LIMIT_WINDOW_SECONDS",
        "MAX_CONCURRENT_GENERATIONS",
    ):
        monkeypatch.setenv(key, empty)
    assert api._env_int("BACKEND_PORT", 8000) == 8000
    state = api.create_app().state
    assert (state.limiter.limit, state.limiter.window) == (10, 60)
    for _ in range(3):
        assert not state.slots.locked()
        await state.slots.acquire()
    assert state.slots.locked()


def test_numeric_environment_minimum(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "0")
    assert api.create_app().state.limiter.limit == 1
    monkeypatch.setenv("BACKEND_PORT", "8100")
    assert api._env_int("BACKEND_PORT", 8000) == 8100


@pytest.mark.parametrize("empty", ["", " \t "])
def test_default_origins_for_blank_environment(monkeypatch, empty):
    monkeypatch.setenv("ALLOWED_ORIGINS", empty)
    monkeypatch.setenv("FRONTEND_PORT", empty)
    assert api.create_app().state.origins == [ORIGIN, "http://127.0.0.1:5173"]
    monkeypatch.setenv("FRONTEND_PORT", "  5174\t")
    assert api.allowed_origins() == ["http://localhost:5174", "http://127.0.0.1:5174"]


@pytest.mark.parametrize(
    ("host", "expected"), [("", "127.0.0.1"), (" \t", "127.0.0.1"), (" localhost ", "localhost")]
)
def test_backend_host(monkeypatch, host, expected):
    run = Mock()
    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.setenv("BACKEND_HOST", host)
    monkeypatch.setenv("BACKEND_PORT", " 8100 ")
    api.main()
    run.assert_called_once_with(api.app, host=expected, port=8100, access_log=False)


async def test_cors_and_cross_origin_generation(client, generate):
    for origin in [ORIGIN, "http://127.0.0.1:5173", "https://other.invalid"]:
        response = await client.options(
            "/api/generate",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        if origin.startswith("https"):
            assert response.status_code == 400
            assert "access-control-allow-origin" not in response.headers
        else:
            assert response.headers["access-control-allow-origin"] == origin
            assert "access-control-allow-credentials" not in response.headers
    for headers in [{"Origin": "https://other.invalid"}, {"Sec-Fetch-Site": "cross-site"}]:
        response = await client.get("/generateGame?prompt=x&stream=false", headers=headers)
        assert response.status_code == 403
    generate.assert_not_awaited()


async def test_cors_override(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "*, https://games.example , https://local.example/")
    app = api.create_app()
    assert app.state.origins == ["https://games.example", "https://local.example"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        response = await c.get("/health", headers={"Origin": "https://games.example"})
        assert response.headers["access-control-allow-origin"] == "https://games.example"


@pytest.mark.parametrize("prompt", ["", " \t\n", "中" * 1001])
async def test_bad_prompts(client, prompt, generate):
    for url in ("/api/generate", "/api/generate/stream", "/generateGame"):
        response = await client.post(url, json={"prompt": prompt})
        assert response.status_code == 422
    response = await client.get("/generateGame", params={"prompt": prompt})
    assert response.status_code == 422
    generate.assert_not_called()


async def test_trim_log_and_base64(client, generate, caplog):
    caplog.set_level(logging.INFO, logger=api.__name__)
    for url in ["/api/generate", "/generateGame"]:
        response = await client.post(
            url, json={"prompt": "  test\r\nFORGED\x1b[0m  ", "stream": False}
        )
        assert response.status_code == 200
        files = response.json()["files"]
        assert base64.b64decode(files["index.html"]).decode("utf-8") == FILES["index.html"]
        generate.assert_awaited_with("test\r\nFORGED\x1b[0m")
    assert "FORGED" not in caplog.text
    response = await client.get("/generateGame", params={"prompt": " test ", "stream": "false"})
    assert response.json()["files"] == encode_files(FILES)
    generate.assert_awaited_with("test")


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (RuntimeError("secret"), 500),
        (ConfigurationError("secret"), 503),
        (GenerationError("secret"), 502),
        (ValidationError("secret"), 400),
        (HTTPException(400, "安全检查失败"), 400),
    ],
)
async def test_error_mapping(client, generate, error, status):
    generate.side_effect = error
    response = await client.post("/api/generate", json=REQUEST)
    assert response.status_code == status
    assert "secret" not in response.text and "Traceback" not in response.text


async def test_guard_rejection_stays_400(client, generate):
    generate.return_value = {**FILES, "evil.JS": "fetch('/api')"}
    response = await client.post("/api/generate", json=REQUEST)
    assert response.status_code == 400
    assert "安全" in response.json()["detail"]
    assert "fetch" in response.text and "/api" not in response.text


@pytest.mark.parametrize("url", ["/api/generate/stream", "/generateGame", "/generateGame?prompt=x"])
async def test_sse_sequence_and_complete_files(client, monkeypatch, url):
    set_stream(
        monkeypatch,
        {"type": "progress", "accumulated": 23, "text": "secret"},
        {"type": "file", "name": "raw.js", "content": "secret"},
        {"type": "complete", "files": encode_files(FILES)},
    )
    headers = {"Origin": ORIGIN}
    if "?" in url:
        response = await client.get(url, headers=headers)
    else:
        response = await client.post(url, json=REQUEST, headers=headers)
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert "secret" not in response.text
    frames = events(response)
    assert [frame["type"] for frame in frames] == [
        "progress",
        "progress",
        "file",
        "file",
        "complete",
    ]
    assert frames[1]["length"] == 23
    assert {f["name"]: f["content"] for f in frames[2:4]} == encode_files(FILES)
    assert frames[-1]["files"] == encode_files(FILES)
    assert frames[-1]["fileCount"] == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"x.js": "%%%!"},
        {"x.js": "/w=="},
        {"x.js": None},
        {"../x.js": "YWJj"},
        encode_files({"x.HTM": "<iframe>"}),
        encode_files({"x.Js": "eval(x)"}),
        encode_files({"x.css": "@import 'x';"}),
        encode_files({"x.mjs": "play()"}),
    ],
)
async def test_all_or_nothing_sse(client, monkeypatch, bad):
    set_stream(
        monkeypatch,
        {"type": "file", "name": "index.html", "content": "YWJj"},
        {"type": "complete", "files": {**encode_files(FILES), **bad}},
    )
    frames = events(await client.post("/api/generate/stream", json=REQUEST))
    assert [frame["type"] for frame in frames] == ["progress", "error"]
    assert frames[-1]["code"] == 400
    assert all("files" not in f and "content" not in f for f in frames)


@pytest.mark.parametrize(
    "chunks",
    [
        [],
        [RuntimeError("secret")],
        [{"type": "error", "message": "secret"}],
        [{"type": "complete"}],
    ],
)
async def test_stream_errors_are_terminal(client, monkeypatch, chunks):
    set_stream(monkeypatch, *chunks)
    response = await client.post("/api/generate/stream", json=REQUEST)
    assert "secret" not in response.text
    assert [f["type"] for f in events(response)] == ["progress", "error"]


async def test_ip_limit_shared_between_routes_and_reset(client, application, generate):
    application.state.limiter.limit = 1
    assert (await client.post("/api/generate", json=REQUEST)).status_code == 200
    denied = await client.get("/generateGame?prompt=x")
    assert denied.status_code == 429 and int(denied.headers["Retry-After"]) > 0
    application.state.limiter.reset()
    assert (await client.post("/api/generate", json=REQUEST)).status_code == 200


def test_sliding_window(monkeypatch):
    clock = SimpleNamespace(monotonic=lambda: 0)
    monkeypatch.setattr(api, "time", clock)
    limiter = api.RateLimiter(1, 5)
    limiter.check("first")
    limiter.check("second")
    with pytest.raises(HTTPException):
        limiter.check("first")
    clock.monotonic = lambda: 5
    limiter.check("first")


async def test_already_disconnected(application, monkeypatch):
    stream = AsyncMock()
    monkeypatch.setattr(api.deepseek_engine, "generate_game_stream", stream)
    request = SimpleNamespace(app=application, is_disconnected=AsyncMock(return_value=True))
    assert [x async for x in api.stream_game_generation("test", request)] == []
    stream.assert_not_called()


async def test_disconnect_retrieves_completed_read_error(monkeypatch):
    set_stream(monkeypatch, RuntimeError("upstream failed"))
    request = SimpleNamespace(is_disconnected=AsyncMock(side_effect=[False, True]))
    create_task = asyncio.create_task
    retrieved = Mock()

    def tracked_read(coro):
        task = create_task(coro)
        retrieved.side_effect = task.exception
        task.exception = retrieved
        return task

    monkeypatch.setattr(asyncio, "create_task", tracked_read)
    assert [chunk async for chunk in api._chunks(request, "test")] == []
    retrieved.assert_called_once_with()


@pytest.mark.parametrize("cancel", [True, False])
async def test_close_pending_read(application, monkeypatch, cancel):
    entered = asyncio.Event()
    closed = asyncio.Event()

    async def waiting(prompt):
        try:
            entered.set()
            await asyncio.Event().wait()
            yield {}
        finally:
            closed.set()

    monkeypatch.setattr(api.deepseek_engine, "generate_game_stream", waiting)
    request = SimpleNamespace(app=application, is_disconnected=AsyncMock(return_value=False))
    stream = api.stream_game_generation("test", request)
    await anext(stream)
    task = asyncio.create_task(anext(stream))
    await asyncio.wait_for(entered.wait(), 2)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        request.is_disconnected.return_value = True
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(task, 2)
    assert closed.is_set()


async def test_concurrency_limit_keeps_health_responsive(client, application, generate):
    application.state.slots = asyncio.Semaphore(1)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def delayed(prompt):
        entered.set()
        await release.wait()
        return FILES

    generate.side_effect = delayed
    first = asyncio.create_task(client.post("/api/generate", json=REQUEST))
    await asyncio.wait_for(entered.wait(), 2)
    second = asyncio.create_task(client.post("/api/generate", json=REQUEST))
    try:
        health = await asyncio.wait_for(client.get("/health"), 2)
        assert health.status_code == 200
        assert generate.await_count == 1
    finally:
        release.set()
        responses = await asyncio.wait_for(asyncio.gather(first, second), 2)
    assert [response.status_code for response in responses] == [200, 200]
    assert generate.await_count == 2
