"""Redirects during resumable uploads, with a local server for each host."""
import asyncio
import io
import tempfile
from contextlib import asynccontextmanager

from aiohttp import web
import pytest
from tusclient.exceptions import TusCommunicationError

from tests.test_transport import call
from transloadit import tus
from transloadit.async_client import AsyncTransloadit
from transloadit.client import Transloadit

FILE = b"content of the file"


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr("tusclient.uploader.uploader.time.sleep", lambda delay: None)


class UploadServer:
    def __init__(self):
        self.requests = []
        self.redirects = {}
        self.unavailable = 0
        self.patch_headers = None
        self.head = 200, {"Upload-Offset": "0"}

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
            offset = int(request.headers["Upload-Offset"]) + len(body)
            headers = {"Upload-Offset": str(offset)} if self.patch_headers is None else self.patch_headers
            return web.Response(status=204, headers=headers)
        if request.method == "HEAD":
            status, headers = self.head
            return web.Response(status=status, headers=headers)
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


async def upload(mode, server, retries=0, file=None):
    cls = Transloadit if mode == "sync" else AsyncTransloadit
    client = cls("key", "secret", service=server.url)
    assembly = client.new_assembly()
    assembly.add_file(file or io.BytesIO(FILE))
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
@pytest.mark.parametrize("status", [301, 302, 303])
def test_upload_stops_at_a_redirect_that_drops_the_content(mode, status):
    async def scenario():
        async with serve() as server:
            server.redirects["PATCH", "/uploads/1"] = status, "/uploads/2"
            with pytest.raises(TusCommunicationError, match=f"status {status}.*not repeat the request") as caught:
                await upload(mode, server, retries=3)
            assert caught.value.status_code == status
            assert server.requests[-1] == ("PATCH", "/uploads/1", FILE)
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("status", [301, 302, 303])
def test_upload_creation_does_not_become_another_request(mode, status):
    async def scenario():
        async with serve() as server:
            server.redirects["POST", "/uploads"] = status, "/moved"
            with pytest.raises(TusCommunicationError, match=f"status {status}.*not repeat the request"):
                await upload(mode, server)
            assert server.requests[-1][:2] == ("POST", "/uploads")
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("headers", [
    {"Upload-Offset": "0"}, {"Upload-Offset": "1000"}, {"Upload-Offset": "text"}, {},
])
def test_upload_stops_at_an_unexpected_offset(mode, headers):
    async def scenario():
        async with serve() as server:
            server.patch_headers = headers
            with pytest.raises(TusCommunicationError, match="answered with offset"):
                await upload(mode, server, retries=3)
            assert [request[0] for request in server.requests].count("PATCH") == 1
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
def test_upload_succeeds_if_only_the_last_answer_was_lost(mode):
    async def scenario():
        async with serve() as server:
            server.unavailable = 1
            server.head = 200, {"Upload-Offset": str(len(FILE))}
            response = await upload(mode, server, retries=1)
            assert response.data["ok"] == "ASSEMBLY_UPLOADING"
            assert server.requests[-1][0] == "HEAD"
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("head", [(500, {"Upload-Offset": "5"}), (200, {"Upload-Offset": "text"}),
                                  (200, {"Upload-Offset": "-1"}), (200, {"Upload-Offset": "1000"})])
def test_upload_does_not_continue_at_an_invalid_offset(mode, head):
    async def scenario():
        async with serve() as server:
            server.unavailable = 1
            server.head = head
            with pytest.raises(TusCommunicationError, match="retrieve offset"):
                await upload(mode, server, retries=1)
            assert server.requests[-1][0] == "HEAD"
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_upload_continues_after_the_stored_part(mode):
    async def scenario():
        async with serve() as server:
            server.unavailable = 1
            server.head = 200, {"Upload-Offset": "5"}
            await upload(mode, server, retries=1)
            assert server.requests[-1] == ("PATCH", "/uploads/1", FILE[5:])
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_text_file_with_several_parts_is_complete(mode, monkeypatch):
    text = "\u00e9" * 10
    # Reading n characters of a text file sends more than n bytes.
    original = tus.Uploader.__init__
    monkeypatch.setattr(tus.Uploader, "__init__", lambda self, *args, **kwargs:
                        original(self, *args, **{**kwargs, "chunk_size": 4}))

    async def scenario():
        async with serve() as server:
            with tempfile.TemporaryFile("w+", encoding="utf-8") as file:
                file.write(text)
                file.flush()
                await upload(mode, server, file=file)
            sent = b"".join(body for method, _, body in server.requests if method == "PATCH")
            assert sent.decode() == text
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_upload_still_retries_after_an_error(mode):
    async def scenario():
        async with serve() as server:
            server.unavailable = 2
            await upload(mode, server, retries=2)
            assert [request[0] for request in server.requests[2:]] == ["PATCH", "HEAD", "PATCH", "HEAD", "PATCH"]
            assert server.requests[-1] == ("PATCH", "/uploads/1", FILE)
    asyncio.run(scenario())
