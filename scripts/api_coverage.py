"""Compare the requests this SDK really sends with the public OpenAPI document.

Usage: poetry run python scripts/api_coverage.py [--update]

Set TRANSLOADIT_OPENAPI to a local copy of the document to run offline. Every public
method needs a sample in CALLS or a reason in NO_REQUEST. Samples run against a
loopback server; connections to any other host are refused.
"""
import argparse
import asyncio
import faulthandler
import importlib
import inspect
import io
import json
import os
import pkgutil
import re
import sys
from collections import defaultdict
from pathlib import Path
from unittest.mock import call
from urllib.request import urlopen

from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # Check this checkout, not an installed release.

import transloadit
from transloadit.async_client import AsyncTransloadit
from transloadit.client import Transloadit

BASELINE = Path(__file__).with_name("api_coverage_baseline.txt")
OPENAPI_URL = "https://api2.transloadit.com/openapi.json"
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}
RESUMABLE = "/resumable/files"
UPLOAD_ID = "sample-upload"
ID = "a" * 32
TIME_LIMIT = 60  # Seconds for the whole run, the download included.

# Names apply to the sync class and to its Async twin.
CALLS = {
    "Transloadit.get_assembly": [call(ID), call(assembly_url=f"/assemblies/{ID}")],
    "Transloadit.list_assemblies": [call({"pagesize": 1})],
    "Transloadit.cancel_assembly": [call(ID), call(assembly_url=f"/assemblies/{ID}")],
    "Transloadit.get_template": [call(ID)],
    "Transloadit.list_templates": [call({"pagesize": 1})],
    "Transloadit.update_template": [call(ID, {"name": "sample"})],
    "Transloadit.delete_template": [call(ID)],
    "Transloadit.get_bill": [call(month=1, year=2026)],
    "Assembly.create": [call(wait=True), call(resumable=False)],
    "Template.create": [call()],
}

NO_REQUEST = {
    "returns a local builder": "Transloadit.new_assembly Transloadit.new_template",
    "signs locally": "Transloadit.calc_signature Transloadit.get_signed_smart_cdn_url",
    "closes the local session": "Transloadit.aclose Transloadit.close Request.aclose",
    "edits or reads local options": (
        "OptionBuilder.add_step OptionBuilder.remove_step OptionBuilder.get_options "
        "Assembly.add_step Assembly.remove_step Assembly.get_options "
        "Assembly.add_file Assembly.remove_file "
        "Template.add_step Template.remove_step Template.get_options"
    ),
    "reads local state": (
        "Request.session Response.data Response.status_code Response.headers"
    ),
    "generic transport, the caller picks the path": (
        "Request.get Request.post Request.put Request.delete Request.public"
    ),
}


def new_assembly(client):
    assembly = client.new_assembly()
    assembly.add_file(io.BytesIO(b"sample"))
    return assembly


TARGETS = {
    "Transloadit": lambda client: client,
    "Assembly": new_assembly,
    "Template": lambda client: client.new_template("sample"),
}


def public_methods():
    """List Class.member for all public classes in the package, inherited members included."""
    found = set()
    modules = [info.name for info in pkgutil.walk_packages(transloadit.__path__, "transloadit.")]
    for module in ["transloadit", *modules]:
        for name, cls in inspect.getmembers(importlib.import_module(module), inspect.isclass):
            if name.startswith("_") or not cls.__module__.startswith("transloadit"):
                continue
            for base in cls.__mro__:
                if base.__module__.startswith("transloadit"):
                    found.update(
                        f"{cls.__name__}.{member}"
                        for member, value in vars(base).items()
                        if not member.startswith("_")
                        and (callable(value) or hasattr(value, "__get__"))
                    )
    return found


def load_operations():
    source = os.environ.get("TRANSLOADIT_OPENAPI")
    if source:
        document = json.loads(Path(source).expanduser().read_text(encoding="utf-8"))
    else:
        with urlopen(OPENAPI_URL, timeout=30) as response:
            document = json.load(response)
    for path, item in document["paths"].items():
        if "$ref" in item:
            sys.exit(f"Unsupported OpenAPI document: path item {path} is a $ref")
        if not all(re.fullmatch(r"[^{}]*|{[^{}]+}", part) for part in path.split("/")):
            sys.exit(f"Unsupported OpenAPI document: {path} mixes text and a parameter in a segment")
    return {
        (method.upper(), path): operation["operationId"]
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if method in HTTP_METHODS
    }


def match_operation(operations, method, path):
    parts = path.split("/")
    matches = []
    for (candidate_method, template), operation_id in operations.items():
        names = template.split("/")
        literal = [not name.startswith("{") for name in names]
        if candidate_method == method and len(names) == len(parts) and all(
            name == part if fixed else part
            for name, part, fixed in zip(names, parts, literal)
        ):
            matches.append((literal, operation_id))
    return max(matches)[1] if matches else None  # The leftmost literal wins.


def is_resumable(path):
    return path == RESUMABLE or path.startswith(RESUMABLE + "/")


def loopback_only(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
    elif event == "socket.getaddrinfo":
        host = args[0]
    else:
        return
    if host not in {"127.0.0.1", "::1", "localhost", None}:
        raise PermissionError(f"API coverage samples may not connect to {host}")


async def record_requests(methods):
    """Run every sample and return {method: {(HTTP method, path), ...}} plus failures."""
    seen = set()

    async def handle(request):
        body = await request.read()
        path = request.rel_url.raw_path
        seen.add((request.method, path))
        origin = f"http://{request.host}"
        created = request.method == "POST" and path in {"/assemblies", RESUMABLE}
        if is_resumable(path):
            return web.Response(status=201 if created else 204, headers={
                "Location": f"{origin}{RESUMABLE}/{UPLOAD_ID}",
                "Tus-Resumable": "1.0.0",
                "Upload-Offset": str(0 if created else len(body)),
            })
        return web.json_response({
            "ok": "ASSEMBLY_UPLOADING" if created else "ASSEMBLY_COMPLETED",
            "assembly_ssl_url": f"{origin}/assemblies/{ID}",
            "tus_url": origin + RESUMABLE,
            "info": {"retryIn": 0},
        })

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    recorded, failures = {}, []
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        service = f"http://127.0.0.1:{runner.addresses[0][1]}"
        for method in sorted(methods):
            class_name, name = method.split(".")
            client_class = AsyncTransloadit if class_name.startswith("Async") else Transloadit
            recorded[method] = set()
            for sample in CALLS[method.removeprefix("Async")]:
                seen.clear()
                client = client_class("sample-key", "sample-secret", service=service)
                try:
                    target = TARGETS[class_name.removeprefix("Async")](client)
                    # Sync calls block, so keep them off the loop that serves them.
                    result = await asyncio.to_thread(
                        getattr(target, name), *sample.args, **sample.kwargs
                    )
                    if inspect.isawaitable(result):
                        await result
                    if not seen:
                        failures.append(f"{method}: {sample} sent no request")
                except Exception as error:
                    failures.append(f"{method}: {sample} raised {error!r}")
                finally:
                    if client_class is AsyncTransloadit:
                        await client.aclose()
                recorded[method] |= seen
    finally:
        await runner.cleanup()
    return recorded, failures


def main():
    parser = argparse.ArgumentParser(description="Check which API operations the SDK supports.")
    parser.add_argument("--update", action="store_true", help="rewrite the baseline file")
    update = parser.parse_args().update

    faulthandler.dump_traceback_later(TIME_LIMIT, exit=True)  # Fail instead of hanging.
    operations = load_operations()
    os.environ["no_proxy"] = os.environ["NO_PROXY"] = "*"
    sys.addaudithook(loopback_only)

    methods = public_methods()
    names = {method.removeprefix("Async") for method in methods}
    skipped = {name for group in NO_REQUEST.values() for name in group.split()}
    failures = [
        f"{method}: add a sample to CALLS or a reason to NO_REQUEST"
        for method in sorted(methods)
        if method.removeprefix("Async") not in CALLS.keys() | skipped
    ]
    failures += [f"{name}: no such public method, remove it" for name in
                 sorted((CALLS.keys() | skipped) - names)]
    failures += [f"{name}: listed in both CALLS and NO_REQUEST" for name in
                 sorted(CALLS.keys() & skipped)]
    recorded, call_failures = asyncio.run(
        record_requests(method for method in methods if method.removeprefix("Async") in CALLS)
    )
    failures += call_failures

    reached, lines = defaultdict(set), set()
    for method, requests in recorded.items():
        for request in requests:
            operation_id = match_operation(operations, *request)
            if operation_id:
                reached[operation_id].add(method)
            else:
                lines.add("outside {} {}".format(*request))
    for (_, path), operation_id in operations.items():
        sent_by = ", ".join(sorted(reached[operation_id]))
        if is_resumable(path):
            lines.add(f"resumable {operation_id}: {sent_by or 'not observed'}")
        else:
            lines.add(f"supported {operation_id}: {sent_by}" if sent_by else f"missing {operation_id}")

    print("\n".join(sorted(lines)))
    for kind in ("supported", "missing", "outside"):
        print(f"{kind}: {sum(line.startswith(kind) for line in lines)}")
    print("Resumable requests are sent by the tuspy library and never count as missing.")

    if update and not failures:
        BASELINE.write_text("".join(f"{line}\n" for line in sorted(lines)), encoding="utf-8")
        print(f"Updated {BASELINE.name}")
    elif not update:
        known = set(BASELINE.read_text(encoding="utf-8").splitlines())
        failures += [f"{BASELINE.name}: add line '{line}'" for line in sorted(lines - known)]
        failures += [f"{BASELINE.name}: remove line '{line}'" for line in sorted(known - lines)]
    for failure in failures:
        print(f"FAIL {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
