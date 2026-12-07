"""The REST helper against something that does not speak HTTP."""

from __future__ import annotations

import asyncio

import pytest

from app.logic import ha_client


async def _serve(answer: bytes):
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read(1024)
        writer.write(answer)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        b"SSH-2.0-dummy\r\n",  # another protocol's banner
        b"",  # closed without a word
        b"HTTP/1.1 banana\r\n\r\n",  # a status line that is none
    ],
)
async def test_an_answer_that_is_not_http_is_unreachable_not_a_crash(answer: bytes) -> None:
    server, port = await _serve(answer)
    try:
        with pytest.raises(ha_client.Unreachable):
            await ha_client.rest_get(f"http://127.0.0.1:{port}", "/api/states/sensor.example", "dummy-token", timeout=3)
    finally:
        server.close()
        await server.wait_closed()
