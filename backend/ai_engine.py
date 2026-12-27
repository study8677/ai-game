"""Asynchronous DeepSeek client and bounded model output parsing."""

import asyncio
import base64
import json
import os
import re
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
from dotenv import dotenv_values
from openai import APITimeoutError, AsyncOpenAI

if __package__:
    from .guard import validate_filename
else:  # uvicorn app:app from backend/
    from guard import validate_filename

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / ".env", ROOT / "config.env"):
    for key, value in dotenv_values(path, interpolate=False).items():
        if (
            key
            in {
                "DEEPSEEK_API_KEY",
                "DEEPSEEK_MODEL",
                "ALLOWED_ORIGINS",
                "FRONTEND_PORT",
                "BACKEND_HOST",
                "BACKEND_PORT",
                "RATE_LIMIT_REQUESTS",
                "RATE_LIMIT_WINDOW_SECONDS",
                "MAX_CONCURRENT_GENERATIONS",
            }
            and value is not None
        ):
            os.environ.setdefault(key, value)

MAX_FILES = 10
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = MAX_TOTAL_BYTES * 2
_FENCE = re.compile(r"```[\w-]*[ \t]*\r?\n(.*)\n```", re.S)
_FILE = re.compile(r"<FILE:(?P<name>[^>]+)>(?P<body>.*?)</FILE:(?P=name)>", re.S)


class GenerationError(Exception):
    """An upstream generation failure."""


class ConfigurationError(GenerationError):
    """The provider is not configured."""


class ValidationError(GenerationError):
    """Generated output does not satisfy the game file contract."""


def validate_files(files: dict[str, str]) -> dict[str, str]:
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES:
        raise ValidationError("游戏文件数量无效")
    total = 0
    names = set()
    for name, content in files.items():
        try:
            validate_filename(name)
        except ValueError:
            raise ValidationError("游戏文件名无效") from None
        if name.lower() in names:
            raise ValidationError("游戏文件名重复")
        names.add(name.lower())
        if not isinstance(content, str) or not content.strip():
            raise ValidationError("游戏文件内容无效")
        try:
            size = len(content.encode("utf-8"))
        except UnicodeError:
            raise ValidationError("游戏文件编码无效") from None
        total += size
        if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValidationError("游戏文件大小超限")
    return files


def encode_files(files: dict[str, str]) -> dict[str, str]:
    return {
        name: base64.b64encode(text.encode("utf-8")).decode("ascii") for name, text in files.items()
    }


def _unique_dict(pairs):
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise ValidationError("文件字段无效或重复")
        result[key] = value
    return result


def _unfence(text: str) -> str:
    text = text.strip()
    match = _FENCE.fullmatch(text)
    return match[1].strip() if match else text


def _legacy_files(text: str) -> dict[str, str]:
    """Accept only a complete sequence of matching legacy FILE blocks."""
    pairs = []
    while text:
        match = _FILE.match(text)
        if not match or "<FILE:" in match["body"] or "</FILE:" in match["body"]:
            raise ValidationError("文件标记无效")
        pairs.append((match["name"], _unfence(match["body"])))
        if len(pairs) > MAX_FILES:
            raise ValidationError("游戏文件数量超限")
        text = text[match.end() :].lstrip()
    return _unique_dict(pairs)


class DeepSeekEngine:
    def __init__(self):
        self.client: AsyncOpenAI | None = None

    @property
    def configured(self) -> bool:
        return bool(os.getenv("DEEPSEEK_API_KEY", "").strip())

    def _client(self) -> AsyncOpenAI:
        if self.client is None:
            if not self.configured:
                raise ConfigurationError("未配置 DEEPSEEK_API_KEY")
            self.client = AsyncOpenAI(
                api_key=os.environ["DEEPSEEK_API_KEY"].strip(),
                base_url="https://api.deepseek.com",
                timeout=httpx.Timeout(60.0, connect=10.0),
                max_retries=1,
            )
        return self.client

    async def close(self):
        if self.client is not None:
            await self.client.close()
            self.client = None

    def extract_files_from_text(self, text: str) -> dict[str, str]:
        if not isinstance(text, str):
            raise ValidationError("缺少模型输出")
        try:
            if len(text.encode("utf-8")) > MAX_RESPONSE_BYTES:
                raise ValidationError("模型输出超限")
            text = _unfence(text)
            if text.startswith("<FILE:"):
                files = _legacy_files(text)
            else:
                payload = json.loads(text, object_pairs_hook=_unique_dict)
                files = payload["files"]
                if isinstance(files, list):
                    files = _unique_dict((item["name"], item["content"]) for item in files)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ValidationError("模型返回的 JSON 格式无效") from None
        return validate_files(files)

    async def _request(self, prompt: str, *, stream: bool):
        return await self._client().chat.completions.create(
            model=os.getenv("DEEPSEEK_MODEL", "").strip() or "deepseek-chat",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "根据需求编写完整可玩的中文 HTML5 Canvas 游戏。"
                        "优先用单文件 index.html，包含 lang=zh-CN、UTF-8 声明和内联 CSS、JS。"
                        "禁止外链、网络请求、动态执行代码和 HTML 事件属性，使用 addEventListener。"
                        "禁止使用 innerHTML、outerHTML 和 data: URL，更新文字请用 textContent。"
                        "只输出 JSON 对象，files 是文件名到源码字符串的映射，"
                        '例如 {"files":{"index.html":"<!doctype html>..."}}。'
                        "只可使用同目录 HTML、CSS、JS 文件。"
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
            stream=stream,
            max_tokens=8192,
        )

    async def generate_game_sync(self, user_input: str) -> dict[str, str]:
        """Non-streaming HTTP response, still using asynchronous I/O."""
        try:
            response = await self._request(user_input, stream=False)
            return self.extract_files_from_text(response.choices[0].message.content)
        except GenerationError:
            raise
        except (APITimeoutError, httpx.TimeoutException, asyncio.TimeoutError, TimeoutError):
            raise GenerationError("生成请求超时") from None
        except Exception:
            raise GenerationError("生成请求失败") from None

    async def generate_game_stream(self, user_input: str) -> AsyncIterator[dict]:
        """Only counts are streamed until the entire JSON document has been validated."""
        try:
            stream = await self._request(user_input, stream=True)
            parts = []
            size = reported = 0
            try:
                async for chunk in stream:
                    if not chunk.choices:
                        continue
                    part = chunk.choices[0].delta.content
                    if not part:
                        continue
                    size += len(part.encode("utf-8"))
                    if size > MAX_RESPONSE_BYTES:
                        raise ValidationError("模型输出超限")
                    parts.append(part)
                    if not reported or size - reported >= 512:
                        reported = size
                        yield {"type": "progress", "accumulated": size}
            finally:
                await stream.close()
            files = self.extract_files_from_text("".join(parts))
            yield {"type": "complete", "files": encode_files(files)}
        except GenerationError:
            raise
        except (APITimeoutError, httpx.TimeoutException, asyncio.TimeoutError, TimeoutError):
            raise GenerationError("生成请求超时") from None
        except Exception:
            raise GenerationError("生成请求失败") from None


deepseek_engine = DeepSeekEngine()
