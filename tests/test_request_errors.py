"""Network errors keep their class and do not contain the request URL or the signed body."""
import asyncio
import io
import traceback
import types
from contextlib import asynccontextmanager

import aiohttp
import pytest
import requests
from tusclient.exceptions import TusCommunicationError, TusUploadFailed

from tests.test_transport import call
from transloadit import async_request, request, tus
from transloadit.async_client import AsyncTransloadit
from transloadit.client import Transloadit

# Part of the Auth Key, the signature and the IDs, so of everything that must not appear.
MARKER = "MARKER"

OPERATIONS = {
    "list": ("list_assemblies", {"params": {"note": "it's (a) test"}}),
    "get template": ("get_template", {"template_id": f"{MARKER} 'id'"}),
    "update template": ("update_template", {"template_id": MARKER, "data": {"name": MARKER}}),
    "delete template": ("delete_template", {"template_id": MARKER}),
    "get assembly": ("get_assembly", {"assembly_id": MARKER}),
    "cancel assembly": ("cancel_assembly", {"assembly_id": MARKER}),
}

# Behavior of the server: the class with requests and the class with aiohttp.
FAILURES = {
    "refused": (requests.ConnectionError, aiohttp.ClientConnectorError),
    "no TLS": (requests.exceptions.SSLError, aiohttp.ClientConnectorSSLError),
    "closed": (requests.ConnectionError, aiohttp.ServerDisconnectedError),
    "invalid answer": (requests.ConnectionError, aiohttp.ClientResponseError),
    "short body": (requests.exceptions.ChunkedEncodingError, aiohttp.ClientPayloadError),
    "invalid chunk": (requests.exceptions.ChunkedEncodingError, aiohttp.ClientResponseError),
    "timeout": (requests.ReadTimeout, aiohttp.SocketTimeoutError),
    "proxy refuses": (requests.exceptions.ProxyError, aiohttp.ClientHttpProxyError),
    "no TLS after proxy": (requests.exceptions.SSLError, aiohttp.ClientConnectorSSLError),
}

ANSWERS = {
    "invalid answer": b"This is not HTTP\r\n\r\n",
    "no TLS": b"This is not TLS\r\n\r\n",
    "short body": b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{",
    "invalid chunk": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nxyz\r\n",
    "proxy refuses": b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n",
    "no TLS after proxy": b"HTTP/1.1 200 OK\r\n\r\n",
}


@asynccontextmanager
async def failing_client(mode, failure, monkeypatch, session=None):
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)

    async def handle(reader, writer):
        try:
            await reader.read(1024)
            if failure == "timeout":
                await asyncio.sleep(1)
            writer.write(ANSWERS.get(failure, b""))
            await writer.drain()
            if failure == "no TLS after proxy":
                await reader.read(1024)
                writer.write(ANSWERS["no TLS"])
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    if failure == "timeout":
        monkeypatch.setattr(request, "TIMEOUT", .1)
        monkeypatch.setattr(async_request, "TIMEOUT", .1)
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    service = f"http://127.0.0.1:{port}"
    if failure == "refused":
        service = "http://127.0.0.1:1"
    elif failure == "no TLS":
        service = service.replace("http", "https")
    elif "proxy" in failure:
        monkeypatch.setenv("https_proxy", service.replace("//", f"//name:{MARKER}@"))
        service = "https://api.invalid"
    if mode == "sync":
        client = Transloadit(MARKER, "secret", service=service)
    else:
        client = AsyncTransloadit(MARKER, "secret", service=service, session=session)
    client.request._sign_data = lambda message: f"sha384:{MARKER}"
    try:
        yield client
    finally:
        if mode == "async":
            await client.aclose()
        server.close()


def find_marker(value, path="error", seen=None):
    """Return the paths to all texts with the marker that are reachable from value."""
    seen = {} if seen is None else seen
    if isinstance(value, (str, bytes)):
        return [path] if MARKER in str(value) else []
    if id(value) in seen or isinstance(value, (type, types.ModuleType, types.TracebackType, types.FunctionType,
                                               types.MethodType, asyncio.AbstractEventLoop, asyncio.Future)):
        return []
    seen[id(value)] = value
    children = {".str()": str(value), ".repr()": repr(value)}
    if isinstance(value, dict):
        children.update({f"[{key!r}]": item for key, item in value.items()})
    elif isinstance(value, (list, tuple, set, frozenset)):
        children.update({f"[{index}]": item for index, item in enumerate(value)})
    names = {*getattr(value, "__dict__", {}), *(name for cls in type(value).__mro__
                                                for name in getattr(cls, "__slots__", ()))}
    if isinstance(value, BaseException):
        names |= {"args", "__cause__", "__context__", "strerror", "filename"}
    children.update({f".{name}": getattr(value, name, None) for name in names})
    return [found for name, child in children.items() for found in find_marker(child, path + name, seen)]


async def fail(client, operation):
    method, arguments = OPERATIONS[operation]
    with pytest.raises(Exception) as caught:
        await call(client, method, **arguments)
    return caught.value


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("failure", FAILURES)
def test_network_error_does_not_contain_the_request_url(mode, operation, failure, monkeypatch):
    async def scenario():
        async with failing_client(mode, failure, monkeypatch) as client:
            error = await fail(client, operation)
            assert type(error) is FAILURES[failure][mode == "async"]
            assert find_marker(error) == []
            assert MARKER not in "".join(traceback.format_exception(error))
    asyncio.run(scenario())


def test_connection_timeout_does_not_contain_the_query():
    class Connector(aiohttp.BaseConnector):
        async def connect(self, *args, **kwargs):
            raise asyncio.TimeoutError

    async def scenario():
        async with aiohttp.ClientSession(connector=Connector()) as session:
            client = AsyncTransloadit("key", "secret", session=session)
            params = {"note": f"it's {MARKER}"}
            for attempt in (client.list_assemblies(params), client.request.get("http://example.com/path", params),
                            client.request.public("GET", "http://example.com/path", params),
                            client.request.public("GET", "http://example.com", params),
                            client.request.public("GET", "http://example.com/path#part", params),
                            client.request.public("GET", f"http://example.com/a b/{MARKER}?b=1", params)):
                with pytest.raises(aiohttp.ConnectionTimeoutError) as caught:
                    await attempt
                assert str(caught.value) == "Connection timeout to host [hidden]"
                assert find_marker(caught.value) == []
    asyncio.run(scenario())


@pytest.mark.parametrize("step", ["create", "send", "offset"])
def test_upload_error_does_not_contain_the_request(step, monkeypatch):
    def refuse(self, prepared, **kwargs):
        raise requests.ConnectionError(f"Failed: {prepared.url}", request=prepared)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", refuse)
    client = tus.TusClient(f"http://127.0.0.1/{MARKER}")
    uploader = client.uploader(file_stream=io.BytesIO(MARKER.encode()), metadata={"name": "value"})
    if step != "create":
        uploader.url = client.url
    with pytest.raises(TusUploadFailed if step == "send" else TusCommunicationError) as caught:
        uploader.get_offset() if step == "offset" else uploader.upload()
    assert str(caught.value) == "Failed: [hidden]"
    assert type(caught.value.__context__) is requests.ConnectionError
    assert find_marker(caught.value) == []


def test_upload_error_after_a_redirect_loop_does_not_contain_the_request(requests_mock):
    url = f"http://127.0.0.1/{MARKER}"
    requests_mock.patch(url, status_code=307, headers={"Location": url})
    uploader = tus.TusClient(url).uploader(file_stream=io.BytesIO(MARKER.encode()))
    uploader.url = url
    with pytest.raises(TusUploadFailed, match="Exceeded 30 redirects") as caught:
        uploader.upload()
    assert type(caught.value.__context__) is requests.TooManyRedirects
    assert find_marker(caught.value) == []


def test_network_error_keeps_other_details(monkeypatch):
    async def scenario():
        async with failing_client("sync", "refused", monkeypatch) as client:
            error = await fail(client, "list")
            assert "Max retries exceeded with url: [hidden] (Caused by" in str(error)
            assert "Failed to establish a new connection" in str(error)
            assert error.request.method == "GET"
            assert error.request.url == "http://127.0.0.1:1"
            assert isinstance(error.args[0].reason.__cause__, ConnectionRefusedError)
        async with failing_client("async", "invalid answer", monkeypatch) as client:
            error = await fail(client, "list")
            assert error.status == 400
            assert error.request_info.method == "GET"
            assert str(error.request_info.real_url) == client.service
            assert f"url='{client.service}'" in str(error)
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("url", ["http://127.0.0.1:port/MARKER", "http://127.0.0.1:99999/MARKER?signature=MARKER", "http:///MARKER"])
def test_invalid_url_error_does_not_contain_the_url(mode, url):
    async def scenario():
        client = (Transloadit if mode == "sync" else AsyncTransloadit)("key", "secret")
        with pytest.raises(ValueError) as caught:
            await call(client.request, "public", "GET", url)
        assert find_marker(caught.value) == []
        if mode == "async":
            await client.aclose()
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_error_that_the_caller_handles_stays_the_same(mode, monkeypatch):
    async def scenario():
        async with failing_client(mode, "refused", monkeypatch) as client:
            own_request = requests.Request("GET", f"http://example.com/{MARKER}").prepare()
            own_error = requests.ConnectionError(f"http://example.com/{MARKER}", request=own_request)
            try:
                raise own_error
            except requests.ConnectionError:
                if mode == "sync":
                    with pytest.raises(requests.ConnectionError):
                        client.list_assemblies()
                else:
                    with pytest.raises(aiohttp.ClientError):
                        await client.list_assemblies()
            assert own_error.request is own_request
            assert own_error.args == (f"http://example.com/{MARKER}",)
    asyncio.run(scenario())


def test_async_error_does_not_contain_the_credentials_of_the_session(monkeypatch):
    async def scenario():
        headers = {"Authorization": f"Bearer {MARKER}", "Cookie": f"id={MARKER}", "X-Trace": "kept"}
        async with aiohttp.ClientSession(headers=headers) as session:
            async with failing_client("async", "invalid answer", monkeypatch, session) as client:
                error = await fail(client, "list")
                assert find_marker(error) == []
                assert error.request_info.headers["x-trace"] == "kept"
                assert session.headers["Authorization"] == f"Bearer {MARKER}"
    asyncio.run(scenario())


def test_sync_error_does_not_contain_the_credentials_of_netrc(monkeypatch, tmp_path):
    netrc = tmp_path / "netrc"
    netrc.write_text(f"machine 127.0.0.1 login name password {MARKER}\n")
    monkeypatch.setenv("NETRC", str(netrc))

    async def scenario():
        async with failing_client("sync", "closed", monkeypatch) as client:
            error = await fail(client, "list")
            assert "Authorization" not in error.request.headers
            assert error.request.headers["transloadit-client"].startswith("python-sdk:")
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("operation", ["list", "get assembly"])
@pytest.mark.parametrize("address", ["127.0.0.1:port", "127.0.0.1:99999", "[invalid"])
@pytest.mark.parametrize("password", [MARKER, f"pass@{MARKER}"])
def test_error_of_an_invalid_proxy_does_not_contain_its_password(mode, operation, address, password, monkeypatch):
    async def scenario():
        async with failing_client(mode, "refused", monkeypatch) as client:
            monkeypatch.setenv("http_proxy", f"http://name:{password}@{address}")
            client.auth_key = client.auth_secret = "other"
            client.request._sign_data = lambda message: "signature"
            assert find_marker(await fail(client, operation)) == []
    asyncio.run(scenario())


@pytest.mark.parametrize("cls", [Transloadit, AsyncTransloadit])
def test_repr_of_the_client_does_not_contain_credentials(cls):
    client = cls("auth-key", "auth-secret")
    for value in (client, client.request, client.new_assembly(), client.new_template("name")):
        assert "auth-" not in repr(value) + str(value)
