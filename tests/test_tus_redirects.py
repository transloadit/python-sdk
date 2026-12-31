"""Redirects during resumable uploads, with a local server for each host."""
import asyncio
import io
from contextlib import asynccontextmanager

from aiohttp import web
import pytest
from tusclient.exceptions import TusCommunicationError

from tests.test_transport import call
from transloadit.async_client import AsyncTransloadit
from transloadit.client import Transloadit

FILE = b"content of the file"


class UploadServer:
    def __init__(self):
        self.requests = []
        self.redirects = {}
        self.unavailable = 0

    async def handle(self, request):
        body = await request.read()
        self.requests.append((request.method, request.path, body))
        if len(self.requests) > 20:
            return web.Response(status=500)  # End an upload that makes no progress.
        if (request.method, request.path) in self.redirects:
            status, location = self.redirects[request.method, request.path]
            return web.Response(status=status, headers={"Location": location})
        if request.path == "/assemblies":
            return web.json_response({"ok": "ASSEMBLY_UPLOADING", "assembly_ssl_url": self.url + "/assemblies/1",
                                      "tus_url": self.url + "/uploads"})
        if request.method == "PATCH":
            if self.unavailable:
                self.unavailable -= 1
                return web.Response(status=503)
            return web.Response(status=204, headers={"Upload-Offset": str(len(body))})
        if request.method == "HEAD":
            return web.Response(headers={"Upload-Offset": "0"})
        return web.Response(status=201, headers={"Location": request.path + "/1"})


@asynccontextmanager
async def serve():
    server = UploadServer()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", server.handle)
    runner = web.AppRunner(app, shutdown_timeout=.1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    server.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    try:
        yield server
    finally:
        await runner.cleanup()


async def upload(mode, server, retries=0):
    cls = Transloadit if mode == "sync" else AsyncTransloadit
    client = cls("key", "secret", service=server.url)
    assembly = client.new_assembly()
    assembly.add_file(io.BytesIO(FILE))
    try:
        return await call(assembly, "create", retries=retries)
    finally:
        if mode == "async":
            await client.aclose()


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("status", [300, 301, 302, 303, 307, 308])
@pytest.mark.parametrize("method,path", [("POST", "/uploads"), ("PATCH", "/uploads/1")])
def test_upload_does_not_go_to_another_host(mode, status, method, path):
    async def scenario():
        async with serve() as first, serve() as second:
            first.redirects[method, path] = status, second.url + path
            with pytest.raises(TusCommunicationError) as caught:
                await upload(mode, first)
            assert second.requests == []
            assert caught.value.status_code == status
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_upload_does_not_go_to_another_host_after_a_redirect_on_the_same_host(mode):
    async def scenario():
        async with serve() as first, serve() as second:
            first.redirects["PATCH", "/uploads/1"] = 307, "/moved/1"
            first.redirects["PATCH", "/moved/1"] = 307, second.url + "/uploads/1"
            with pytest.raises(TusCommunicationError):
                await upload(mode, first)
            assert second.requests == []
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_upload_still_follows_redirects_on_the_same_host(mode):
    async def scenario():
        async with serve() as server:
            server.redirects["POST", "/uploads"] = 307, "/moved"
            server.redirects["PATCH", "/moved/1"] = 307, "/uploads/2"
            server.redirects["PATCH", "/uploads/1"] = 307, "/uploads/2"
            response = await upload(mode, server)
            assert response.data["ok"] == "ASSEMBLY_UPLOADING"
            assert server.requests[-1] == ("PATCH", "/uploads/2", FILE)
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_relative_upload_url_belongs_to_the_last_address(mode):
    async def scenario():
        async with serve() as server:
            server.redirects["POST", "/uploads"] = 307, "/moved/here/"
            server.redirects["POST", "/moved/here/"] = 201, "1"
            await upload(mode, server)
            assert server.requests[-1] == ("PATCH", "/moved/here/1", FILE)
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_upload_does_not_use_the_location_of_an_error(mode):
    async def scenario():
        async with serve() as first, serve() as second:
            first.redirects["POST", "/uploads"] = 500, second.url + "/uploads/1"
            with pytest.raises(TusCommunicationError):
                await upload(mode, first)
            assert second.requests == []
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_upload_still_retries_after_an_error(mode, monkeypatch):
    monkeypatch.setattr("tusclient.uploader.uploader.time.sleep", lambda delay: None)

    async def scenario():
        async with serve() as server:
            server.unavailable = 2
            await upload(mode, server, retries=2)
            assert [request[0] for request in server.requests[2:]] == ["PATCH", "HEAD", "PATCH", "HEAD", "PATCH"]
            assert server.requests[-1] == ("PATCH", "/uploads/1", FILE)
    asyncio.run(scenario())
