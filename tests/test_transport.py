"""Behavioral coverage for handwritten Assembly requests and multipart uploads."""
import asyncio
import hashlib
import hmac
import inspect
import io
import json
from contextlib import asynccontextmanager
from urllib.parse import parse_qs
from unittest import mock

import aiohttp
from aiohttp import web
import pytest
from requests.structures import CaseInsensitiveDict

from transloadit import __version__
from transloadit.upload import get_upload_headers
from transloadit.client import Transloadit
from transloadit.async_client import AsyncTransloadit

ASSEMBLY_ID = "a" * 32


class WireServer:
    def __init__(self):
        self.requests = []

    async def handle(self, request):
        data = b""
        fields = {}
        filenames = {}
        if request.content_type == "multipart/form-data":
            for key, value in (await request.post()).items():
                fields[key] = value.file.read() if isinstance(value, web.FileField) else value
                if isinstance(value, web.FileField):
                    filenames[key] = value.filename
        else:
            data = await request.read()
            if request.content_type == "application/x-www-form-urlencoded":
                fields = {key: values[0] for key, values in parse_qs(data.decode()).items()}
        self.requests.append({"method": request.method, "path": request.path, "body": data,
                              "filenames": filenames, "fields": fields, "query": dict(request.query),
                              "query_items": list(request.query.items()),
                              "headers": CaseInsensitiveDict(request.headers)})
        if request.method == "GET" and request.path == "/assemblies/" + ASSEMBLY_ID:
            return web.json_response({"ok": "ASSEMBLY_COMPLETED", "assembly_id": ASSEMBLY_ID})
        if request.method == "POST" and request.path == "/assemblies" and hasattr(self, "assembly_response"):
            return web.json_response(self.assembly_response)
        if request.method == "POST" and request.path == "/uploads":
            return web.Response(status=201, headers={"Location": "/uploads/1"})
        if request.method == "PATCH" and request.path == "/uploads/1":
            return web.Response(status=204, headers={"Upload-Offset": str(len(data))})
        if request.path == "/templates/empty":
            return web.Response(status=204)
        if request.path == "/templates/whitespace":
            return web.Response(text=" \n")
        if request.path == "/templates/json-null":
            return web.json_response(None)
        return web.json_response({"ok": "OK"})


def test_sync_isolated_transport_preserves_proxy_and_ca_settings(requests_mock, monkeypatch, tmp_path):
    url = "https://api2.transloadit.com/assemblies/" + ASSEMBLY_ID
    endpoint = requests_mock.get(url, json={"ok": "OK"})
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/custom/company-ca.pem")
    netrc = tmp_path / "netrc"
    netrc.write_text("machine api2.transloadit.com login ambient password must-not-leak\n")
    monkeypatch.setenv("NETRC", str(netrc))
    Transloadit("key", "secret").get_assembly(assembly_id=ASSEMBLY_ID)
    assert endpoint.last_request.proxies["https"] == "http://proxy.invalid:3128"
    assert endpoint.last_request.verify == "/custom/company-ca.pem"
    assert "Authorization" not in endpoint.last_request.headers


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_isolated_transports_use_environment_proxy_without_netrc(mode, monkeypatch, tmp_path):
    async def scenario():
        async with wire_client(mode) as (client, server):
            monkeypatch.delenv("http_proxy", raising=False)
            monkeypatch.setenv("HTTP_PROXY", server.url)
            monkeypatch.delenv("no_proxy", raising=False)
            monkeypatch.setenv("NO_PROXY", "")
            netrc = tmp_path / "netrc"
            netrc.write_text("machine 127.0.0.2 login ambient password must-not-leak\n")
            monkeypatch.setenv("NETRC", str(netrc))
            # No server listens here: every request must traverse the proxy.
            client.service = "http://127.0.0.2:1"
            await call(client, "get_assembly", assembly_id=ASSEMBLY_ID)
            await call(client, "cancel_assembly", assembly_id=ASSEMBLY_ID)
            assert len(server.requests) == 2
            assert all("Authorization" not in request["headers"] for request in server.requests)
    asyncio.run(scenario())


def test_async_isolated_transport_reuses_injected_connector_without_credentials(monkeypatch):
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("NO_PROXY", "sdk.invalid")
    async def scenario():
        async with wire_client("async") as (_, server):
            class Resolver(aiohttp.abc.AbstractResolver):
                async def resolve(self, host, port=0, family=0):
                    return [{"hostname": host, "host": "127.0.0.1", "port": port, "family": 2, "proto": 0, "flags": 0}]
                async def close(self):
                    pass
            connector = aiohttp.TCPConnector(resolver=Resolver())
            async with aiohttp.ClientSession(connector=connector, auth=aiohttp.BasicAuth("ambient", "secret"),
                                             headers={"Cookie": "session=must-not-leak"}) as session:
                service = server.url.replace("127.0.0.1", "sdk.invalid")
                async with AsyncTransloadit("key", "secret", service=service, session=session) as client:
                    await client.get_assembly(assembly_id=ASSEMBLY_ID)
                assert not connector.closed and not session.closed
                assert "Authorization" not in server.requests[-1]["headers"]
                assert "Cookie" not in server.requests[-1]["headers"]
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_assembly_capabilities_do_not_borrow_account_credentials(mode, monkeypatch, tmp_path):
    netrc = tmp_path / "netrc"
    netrc.write_text("machine 127.0.0.1 login ambient password must-not-leak\n")
    monkeypatch.setenv("NETRC", str(netrc))
    async def scenario():
        async with wire_client(mode) as (client, server):
            async with aiohttp.ClientSession(auth=aiohttp.BasicAuth("ambient", "secret"),
                                             headers={"Cookie": "ambient-cookie"}) as session:
                if mode == "async":
                    client = AsyncTransloadit("key", "secret", service=server.url, session=session)
                await call(client, "get_assembly", assembly_id=ASSEMBLY_ID)
                await call(client, "cancel_assembly", assembly_url=server.url + "/assemblies/" + ASSEMBLY_ID)
            assert len(server.requests) == 2
            for request in server.requests:
                assert "Authorization" not in request["headers"]
                assert "Cookie" not in request["headers"]
                assert request["query"] == {}
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("encoding,line_ending", [("utf-8", "\n"), ("utf-8", "\r\n"), ("utf-16", "\n")])
def test_text_mode_multipart_preserves_content_and_file_ownership(mode, tmp_path, encoding, line_ending):
    path = tmp_path / "text.txt"
    path.write_bytes(("caf\u00e9" + line_ending).encode(encoding))
    async def scenario():
        async with wire_client(mode) as (client, server):
            if mode == "async":
                client.request._timeout = lambda: aiohttp.ClientTimeout(total=5)
            assembly = client.new_assembly()
            with path.open(encoding=encoding) as upload:
                assembly.add_file(upload, "text")
                if mode == "sync":
                    await asyncio.to_thread(assembly.create, resumable=False)
                else:
                    await assembly.create(resumable=False)
                assert not upload.closed
            assert server.requests[-1]["fields"]["text"] == "caf\u00e9\n".encode()
    asyncio.run(scenario())


def test_get_upload_headers():
    default = {"Transloadit-Client": "python-sdk:" + __version__}
    assert get_upload_headers({"X-Custom": "for the API"}) == default
    assert get_upload_headers({"transloadit-client": "my-app:1", "X-Custom": "a"}) == {
        "Transloadit-Client": "my-app:1"}


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_resumable_uploads_send_client_header(mode):
    async def scenario():
        async with wire_client(mode) as (client, server):
            server.assembly_response = {"ok": "ASSEMBLY_UPLOADING", "assembly_id": ASSEMBLY_ID,
                                        "assembly_ssl_url": server.url + "/assemblies/" + ASSEMBLY_ID,
                                        "tus_url": server.url + "/uploads"}
            client.request.HEADERS = {**client.request.HEADERS, "X-Custom": "for the API"}
            assembly = client.new_assembly()
            assembly.add_file(io.BytesIO(b"content"), "file")
            await call(assembly, "create", retries=0)
            assert ["X-Custom" in request["headers"] for request in server.requests] == [True, False, False]
            assert [(request["method"], request["path"]) for request in server.requests] == [
                ("POST", "/assemblies"), ("POST", "/uploads"), ("PATCH", "/uploads/1")]
            assert server.requests[-1]["body"] == b"content"
            for request in server.requests:
                assert request["headers"].get("Transloadit-Client") == "python-sdk:" + __version__
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_custom_service_can_poll_returned_worker_origin(mode):
    async def scenario():
        async with wire_client(mode) as (client, server), wire_client(mode) as (_, worker):
            server.assembly_response = {"ok": "ASSEMBLY_UPLOADING", "assembly_id": ASSEMBLY_ID,
                                        "assembly_ssl_url": worker.url + "/assemblies/" + ASSEMBLY_ID}
            assembly = client.new_assembly()
            sleep_path = "transloadit.assembly.sleep" if mode == "sync" else "transloadit.async_assembly.asyncio.sleep"
            with mock.patch(sleep_path, new_callable=mock.Mock if mode == "sync" else mock.AsyncMock):
                if mode == "sync":
                    result = await asyncio.to_thread(assembly.create, wait=True)
                else:
                    result = await assembly.create(wait=True)
            assert result.data["ok"] == "ASSEMBLY_COMPLETED"
            assert "Authorization" not in worker.requests[-1]["headers"]
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("host", ["api2.transloadit.com", "api2-morven.transloadit.com"])
def test_legacy_http_assembly_urls_use_https(mode, host):
    async def scenario():
        client = (Transloadit if mode == "sync" else AsyncTransloadit)("key", "secret")
        client.request.public = (mock.Mock if mode == "sync" else mock.AsyncMock)()
        for method, verb in [("get_assembly", "GET"), ("cancel_assembly", "DELETE")]:
            await call(client, method, assembly_url=f"http://{host}/assemblies/{ASSEMBLY_ID}")
            client.request.public.assert_called_with(verb, f"https://{host}/assemblies/{ASSEMBLY_ID}", params=None)
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("host", ["api2-x.other.transloadit.com", "api2-xn--example.transloadit.com"])
def test_assembly_urls_reject_non_api_hosts(mode, host):
    async def scenario():
        client = (Transloadit if mode == "sync" else AsyncTransloadit)("key", "secret")
        client.request.public = (mock.Mock if mode == "sync" else mock.AsyncMock)()
        with pytest.raises(ValueError, match="untrusted Assembly URL"):
            await call(client, "get_assembly", assembly_url=f"https://{host}/assemblies/{ASSEMBLY_ID}")
        client.request.public.assert_not_called()
    asyncio.run(scenario())


@pytest.mark.parametrize("trust_env", [False, True])
def test_isolated_async_calls_preserve_explicit_proxy_configuration(monkeypatch, trust_env):
    # The injected proxy takes precedence over an unusable environment proxy.
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.3:1")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("NO_PROXY", "")
    async def scenario():
        async with wire_client("async") as (_, server):
            proxy_auth = aiohttp.BasicAuth("proxy-user", "proxy-password")
            async with aiohttp.ClientSession(proxy=server.url, proxy_auth=proxy_auth, trust_env=trust_env) as session:
                service = "http://127.0.0.2:1"
                client = AsyncTransloadit("key", "secret", service=service, session=session)
                await client.list_templates()
                await client.get_assembly(assembly_id=ASSEMBLY_ID)
                await client.cancel_assembly(assembly_id=ASSEMBLY_ID)
                assert not session.closed
            assert len(server.requests) == 3
            assert all(request["headers"]["Proxy-Authorization"] == proxy_auth.encode() for request in server.requests)
            assert all("Authorization" not in request["headers"] for request in server.requests)
    asyncio.run(scenario())


def test_async_proxy_selection_matches_signed_calls_with_all_proxy(monkeypatch):
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.2:1")
    monkeypatch.setenv("NO_PROXY", "")
    async def scenario():
        async with wire_client("async") as (client, server):
            await client.list_templates()
            await client.get_assembly(assembly_id=ASSEMBLY_ID)
            assert len(server.requests) == 2
    asyncio.run(scenario())


def test_async_environment_proxy_preserves_proxy_netrc_only(monkeypatch, tmp_path):
    netrc = tmp_path / "netrc"
    netrc.write_text("machine 127.0.0.1 login proxy-user password proxy-password\nmachine 127.0.0.2 login origin-user password must-not-leak\n")
    monkeypatch.setenv("NETRC", str(netrc))
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("NO_PROXY", "")
    async def scenario():
        async with wire_client("async") as (client, server):
            monkeypatch.setenv("HTTP_PROXY", server.url)
            client.service = "http://127.0.0.2:1"
            await client.get_assembly(assembly_id=ASSEMBLY_ID)
            await client.cancel_assembly(assembly_id=ASSEMBLY_ID)
            for request in server.requests:
                assert request["headers"]["Proxy-Authorization"] == aiohttp.BasicAuth("proxy-user", "proxy-password").encode()
            assert "Authorization" not in server.requests[0]["headers"]
            assert "Authorization" not in server.requests[1]["headers"]
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("filename", ["my photo.jpg", "caf\u00e9.jpg", "quote\"name.txt", "newline\r\nname.txt"])
def test_multipart_preserves_original_filename(mode, filename):
    async def scenario():
        async with wire_client(mode) as (client, server):
            upload = io.BytesIO(b"data")
            upload.name = filename
            assembly = client.new_assembly()
            assembly.add_file(upload)
            if mode == "async":
                await assembly.create(resumable=False)
            else:
                await asyncio.to_thread(assembly.create, resumable=False)
            # Quoting must prevent header injection while preserving spaces/UTF-8.
            expected = filename.replace("\r", "%0D").replace("\n", "%0A").replace('"', '%22')
            assert server.requests[-1]["filenames"]["file"] == expected
            assert not upload.closed
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_multipart_field_names_cannot_inject_headers(mode):
    async def scenario():
        async with wire_client(mode) as (client, server):
            options = {"files": {"file\r\nname": io.BytesIO(b"data")},
                       "extra_data": {"quoted\"field": "value"}}
            if mode == "async":
                await client.request.post("/assemblies", **options)
            else:
                await asyncio.to_thread(client.request.post, "/assemblies", **options)
            assert server.requests[-1]["fields"]["file%0D%0Aname"] == b"data"
            assert server.requests[-1]["fields"]["quoted%22field"] == "value"
    asyncio.run(scenario())


@asynccontextmanager
async def wire_client(mode):
    server = WireServer()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", server.handle)
    runner = web.AppRunner(app, shutdown_timeout=.1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    server.url = "http://127.0.0.1:" + str(site._server.sockets[0].getsockname()[1])
    cls = Transloadit if mode == "sync" else AsyncTransloadit
    client = cls("key", "secret", service=server.url)
    try:
        yield client, server
    finally:
        if mode == "async":
            await client.aclose()
        await runner.cleanup()


async def call(client, method, *args, **kwargs):
    operation = getattr(client, method)
    if inspect.iscoroutinefunction(operation):
        return await operation(*args, **kwargs)
    return await asyncio.to_thread(operation, *args, **kwargs)


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("template_id,expected", [("empty", ""), ("whitespace", " \n"), ("json-null", None)])
def test_delete_template_preserves_empty_body_and_json_null(mode, template_id, expected):
    async def scenario():
        async with wire_client(mode) as (client, server):
            response = await call(client, "delete_template", template_id)
            assert response.data == expected
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("params,expected", [
    ({"enabled": True, "unused": None, "ids": [1, None, 2]}, [("enabled", "True"), ("ids", "1"), ("ids", "2")]),
    ([("a", "1"), ("a", "2")], [("a", "1"), ("a", "2")]),
    ("a=x%2Fy&b=two+words", [("a", "x/y"), ("b", "two words")]),
    ({"b": b"x"}, [("b", "x")]),
    ({"s": {1, 2}}, [("s", "1"), ("s", "2")]),
    ({"nested": {"key": "value"}}, [("nested", "key")]),
])
def test_unsigned_get_preserves_requests_parameter_encoding(mode, params, expected):
    async def scenario():
        async with wire_client(mode) as (client, server):
            client.service = "https://api2.transloadit.com"
            if mode == "async":
                response = await client.request.get(server.url + "/unsigned", params=params)
            else:
                response = await asyncio.to_thread(client.request.get, server.url + "/unsigned", params=params)
            assert response.status_code == 200
            assert server.requests[-1]["query_items"] == expected
            assert "signature" not in server.requests[-1]["query"]
    asyncio.run(scenario())


def signed_params(request):
    fields = request["query"] if request["method"] == "GET" else request["fields"]
    digest = hmac.new(b"secret", fields["params"].encode(), hashlib.sha384).hexdigest()
    assert fields["signature"] == "sha384:" + digest
    return json.loads(fields["params"])


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("method,args", [
    ("list_templates", ({"page": 1},)),
    ("update_template", ("abc", {"name": "foo"})),
    ("delete_template", ("abc",)),
])
def test_each_signed_request_has_its_own_nonce(mode, method, args):
    async def scenario():
        async with wire_client(mode) as (client, server):
            await call(client, method, *args)
            await call(client, method, *args)
            nonces = [signed_params(request)["auth"].get("nonce") for request in server.requests]
            assert len(nonces) == 2
            assert all(nonces)
            assert nonces[0] != nonces[1]
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("resumable", [True, False])
def test_each_assembly_retry_has_its_own_nonce(mode, resumable):
    async def scenario():
        async with wire_client(mode) as (client, server):
            server.assembly_response = {"error": "RATE_LIMIT_REACHED", "info": {"retryIn": 0}}
            assembly = client.new_assembly({"steps": {}})
            await call(assembly, "create", resumable=resumable, retries=2)
            nonces = [signed_params(request)["auth"].get("nonce") for request in server.requests]
            assert len(nonces) == 3
            assert all(nonces)
            assert len(set(nonces)) == 3
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("params", [{"auth": {"nonce": "my-nonce"}}, {"nonce": "my-nonce"}])
def test_signed_request_keeps_the_nonce_of_the_caller(mode, params):
    async def scenario():
        async with wire_client(mode) as (client, server):
            await call(client, "list_templates", params)
            sent = signed_params(server.requests[-1])
            assert set(sent["auth"]) - {"nonce"} == {"key", "expires"}
            assert sent["auth"].get("nonce") == params.get("auth", {}).get("nonce")
            assert sent.get("nonce") == params.get("nonce")
    asyncio.run(scenario())
