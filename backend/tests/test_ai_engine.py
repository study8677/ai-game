import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from backend import ai_engine as ai

FILES = {"index.html": "<canvas>中文🎮</canvas>", "game.js": "play()"}
TEXT = json.dumps({"files": FILES}, ensure_ascii=False)


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    constructor = MagicMock()
    constructor.return_value.chat.completions.create = AsyncMock()
    constructor.return_value.close = AsyncMock()
    monkeypatch.setattr(ai, "AsyncOpenAI", constructor)
    return constructor


async def test_missing_key(provider, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    engine = ai.DeepSeekEngine()
    assert not engine.configured
    with pytest.raises(ai.ConfigurationError):
        await engine.generate_game_sync("test")
    with pytest.raises(ai.ConfigurationError):
        await anext(engine.generate_game_stream("test"))
    provider.assert_not_called()


async def test_async_non_streaming_client_is_lazy_and_reused(provider):
    engine = ai.DeepSeekEngine()
    provider.assert_not_called()
    create = provider.return_value.chat.completions.create
    create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=TEXT))]
    )
    for _ in range(2):
        assert await engine.generate_game_sync("游戏") == FILES
    provider.assert_called_once()
    assert provider.call_args.kwargs["timeout"].read == 60
    assert create.await_count == 2
    assert create.await_args.kwargs["stream"] is False
    system = create.await_args.kwargs["messages"][0]
    assert system["role"] == "system"
    for term in ("innerHTML", "outerHTML", "data:", "textContent"):
        assert term in system["content"]
    await engine.close()
    provider.return_value.close.assert_awaited_once()
    assert engine.client is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", "deepseek-chat"), (" \t ", "deepseek-chat"), (" custom-model ", "custom-model")],
)
async def test_model_name(provider, monkeypatch, value, expected):
    monkeypatch.setenv("DEEPSEEK_MODEL", value)
    create = provider.return_value.chat.completions.create
    create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=TEXT))]
    )
    await ai.DeepSeekEngine().generate_game_sync("游戏")
    assert create.await_args.kwargs["model"] == expected


def mock_stream(provider, *parts):
    stream = MagicMock()
    stream.close = AsyncMock()
    stream.__aiter__.return_value = [SimpleNamespace(choices=[])] + [
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=part))])
        for part in parts
    ]
    provider.return_value.chat.completions.create.return_value = stream
    return stream


async def test_real_chunks_progress_then_utf8_files(provider):
    stream = mock_stream(provider, None, TEXT[:10], TEXT[10:])
    output = ai.DeepSeekEngine().generate_game_stream("游戏")
    first = await anext(output)
    assert first == {"type": "progress", "accumulated": 10}
    stream.close.assert_not_awaited()
    assert provider.return_value.chat.completions.create.await_args.kwargs["stream"] is True
    done = await anext(output)
    assert done["type"] == "complete"
    assert {k: base64.b64decode(v).decode() for k, v in done["files"].items()} == FILES
    stream.close.assert_awaited_once()


async def test_stream_limit_closes_connection(monkeypatch, provider):
    monkeypatch.setattr(ai, "MAX_RESPONSE_BYTES", 4)
    stream = mock_stream(provider, "中文")
    with pytest.raises(ai.ValidationError):
        await anext(ai.DeepSeekEngine().generate_game_stream("游戏"))
    stream.close.assert_awaited_once()


@pytest.mark.parametrize("error", [httpx.ReadTimeout("secret"), RuntimeError("secret")])
@pytest.mark.parametrize("stream", [True, False])
async def test_upstream_failure(provider, error, stream):
    provider.return_value.chat.completions.create.side_effect = error
    engine = ai.DeepSeekEngine()
    with pytest.raises(ai.GenerationError) as raised:
        if stream:
            await anext(engine.generate_game_stream("游戏"))
        else:
            await engine.generate_game_sync("游戏")
    assert "secret" not in str(raised.value)
    assert ("超时" in str(raised.value)) == isinstance(error, httpx.TimeoutException)


def test_accepted_formats():
    parse = ai.DeepSeekEngine().extract_files_from_text
    assert parse(f"```json\n{TEXT}\n```") == FILES
    listing = [{"name": key, "content": value} for key, value in FILES.items()]
    assert parse(json.dumps({"files": listing})) == FILES
    assert (
        parse(
            "<FILE:index.html>\n```html\n<canvas>中文🎮</canvas>\n```\n</FILE:index.html>"
            "\n<FILE:game.js>play()</FILE:game.js>"
        )
        == FILES
    )


@pytest.mark.parametrize(
    "response",
    [
        None,
        "",
        "{",
        "{}",
        "[]",
        "<html>fallback</html>",
        '{"files":[]}',
        '{"files":null}',
        '{"files":[{"name":"x.js"}]}',
        '{"files":{"a.js":12}}',
        '{"files":{"x.js":" "}}',
        '{"files":{"x.js":"a","x.js":"b"}}',
        '{"files":{"x.js":"a","X.JS":"b"}}',
        '{"files":{"../x.js":"a"}}',
        '{"files":{"bad.sh":"x"}}',
        r'{"files":{"x.js":"\ud800"}}',
        "<FILE:index.html>x</FILE:other.html>",
        "<FILE:a.js><FILE:b.js>x</FILE:b.js></FILE:a.js>",
        "<FILE:../x.js>x</FILE:../x.js>",
        "<FILE:x.js>x</FILE:x.js>extra",
    ],
)
def test_invalid_response(response):
    with pytest.raises(ai.ValidationError):
        ai.DeepSeekEngine().extract_files_from_text(response)


def test_byte_and_count_limits(monkeypatch):
    monkeypatch.setattr(ai, "MAX_FILE_BYTES", 6)
    monkeypatch.setattr(ai, "MAX_TOTAL_BYTES", 7)
    monkeypatch.setattr(ai, "MAX_FILES", 2)
    assert ai.validate_files({"a.js": "中文", "b.js": "x"})
    for files in [
        {"a.js": "中文x"},
        {"a.js": "中文", "b.js": "xx"},
        {"a.js": "1", "b.js": "2", "c.js": "3"},
    ]:
        with pytest.raises(ai.ValidationError):
            ai.validate_files(files)
    monkeypatch.setattr(ai, "MAX_RESPONSE_BYTES", 1)
    with pytest.raises(ai.ValidationError):
        ai.DeepSeekEngine().extract_files_from_text(TEXT)
