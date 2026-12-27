import pytest


@pytest.hookimpl(optionalhook=True)
def pytest_asyncio_loop_factories():
    """Match uvicorn[standard]'s preferred event loop on each platform."""
    try:
        import uvloop
    except ImportError:
        import asyncio

        return {"asyncio": asyncio.new_event_loop}
    return {"uvloop": uvloop.new_event_loop}
