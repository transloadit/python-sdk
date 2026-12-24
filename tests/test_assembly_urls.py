import io
import unittest
from unittest import mock

import requests_mock

from transloadit.client import Transloadit

from .raw_server import RawServer

ID = "0123456789abcdef0123456789abcdef"
API = "https://api2.transloadit.com"

ACCEPTED = {
    f"https://api2.transloadit.com/assemblies/{ID}": f"{API}/assemblies/{ID}",
    f"http://api2.transloadit.com/assemblies/{ID}": f"{API}/assemblies/{ID}",
    f"https://api2-ab-1.transloadit.com/assemblies/{ID}": (
        f"https://api2-ab-1.transloadit.com/assemblies/{ID}"
    ),
    f"http://api2.ab-1.transloadit.com/assemblies/{ID}": (
        f"https://api2-ab-1.transloadit.com/assemblies/{ID}"
    ),
}

REFUSED = [
    f"/assemblies/{ID}",
    f"//api2.transloadit.com/assemblies/{ID}",
    f"ftp://api2.transloadit.com/assemblies/{ID}",
    f" {API}/assemblies/{ID}",
    f"{API}/assemblies/{ID}\n",
    f"{API}/assemblies/{ID}/",
    f"{API}/assemblies/{ID}?a=b",
    f"{API}/assemblies/{ID}#a",
    f"{API}/assemblies/{ID[1:]}",
    f"{API}/assemblies/{ID}0",
    f"{API}/assemblies/{ID.upper()}",
    f"{API}/assemblies/../{ID}",
    f"{API}//assemblies/{ID}",
    f"{API}/templates/{ID}",
    f"{API}/base/assemblies/{ID}",
    f"{API}:443/assemblies/{ID}",
    f"{API}:8080/assemblies/{ID}",
    f"{API}./assemblies/{ID}",
    f"{API}.example.com/assemblies/{ID}",
    f"{API}@example.com/assemblies/{ID}",
    f"https://user@api2.transloadit.com/assemblies/{ID}",
    f"https://example.com\\@api2.transloadit.com/assemblies/{ID}",
    f"https://example.com/{API}/assemblies/{ID}",
    f"https://example.com/assemblies/{ID}",
    f"https://transloadit.com/assemblies/{ID}",
    f"https://api2xtransloadit.com/assemblies/{ID}",
    f"https://api2-.transloadit.com.example.com/assemblies/{ID}",
    f"https://api2.a.b.transloadit.com/assemblies/{ID}",
    f"https://api2-a_b.transloadit.com/assemblies/{ID}",
    f"https://api2-é.transloadit.com/assemblies/{ID}",
    f"https://api2-.example.com/.transloadit.com/assemblies/{ID}",
    f"{API}/assemblies/{ID}".encode(),
]


def no_connection():
    return mock.patch("socket.socket.connect", side_effect=AssertionError("connected"))


class AssemblyUrlsTest(unittest.TestCase):
    def calls(self, client):
        return {"GET": client.get_assembly, "DELETE": client.cancel_assembly}.items()

    def assert_refused(self, client, urls):
        with no_connection(), mock.patch(
            "socket.getaddrinfo", side_effect=AssertionError("resolved")
        ):
            for method, call in self.calls(client):
                for url in urls:
                    with self.subTest(method=method, url=url), self.assertRaises(ValueError):
                        call(assembly_url=url)

    def test_api_urls_are_requested_over_https(self):
        client = Transloadit("key", "secret", service="http://localhost:1")
        for method, call in self.calls(client):
            for url, expected in ACCEPTED.items():
                with self.subTest(method=method, url=url), requests_mock.Mocker() as mocker:
                    mocker.register_uri(requests_mock.ANY, requests_mock.ANY, json={"ok": "OK"})
                    call(assembly_url=url)
                    sent = [(r.method, r.url.split("?")[0]) for r in mocker.request_history]
                    self.assertEqual(sent, [(method, expected)])

    def test_api_urls_are_requested_over_https_for_a_plain_http_service(self):
        client = Transloadit("key", "secret", service="http://api2.transloadit.com")
        with requests_mock.Mocker() as mocker:
            mocker.get(f"{API}/assemblies/{ID}", json={"ok": "OK"})
            client.get_assembly(assembly_url=f"http://api2.transloadit.com/assemblies/{ID}")

    def test_other_urls_are_refused_without_a_connection(self):
        self.assert_refused(Transloadit("key", "secret"), REFUSED)
        self.assert_refused(
            Transloadit("key", "secret", service="http://localhost:8080/base"),
            REFUSED
            + [
                f"https://localhost:8080/base/assemblies/{ID}",
                f"http://localhost/base/assemblies/{ID}",
                f"http://localhost:80801/assemblies/{ID}",
                f"http://localhost:8080/bas/assemblies/{ID}",
                f"http://localhost:8080/base/base/assemblies/{ID}",
                f"http://localhost:8080/base/assemblies/{ID}?a",
                f"http://localhost:8080/base/assemblies/{ID}\n",
            ],
        )

    def test_service_urls_are_requested_as_they_are(self):
        with RawServer() as server:
            for base_path, prefix in (
                ("", ""),
                ("/", ""),
                ("/base", "/base"),
                ("/base", ""),
                ("/base/", "/base"),
            ):
                client = Transloadit("key", "secret", service=server.url + base_path)
                for method, call in self.calls(client):
                    with self.subTest(method=method, base_path=base_path, prefix=prefix):
                        del server.requests[:]
                        call(assembly_url=f"{server.url}{prefix}/assemblies/{ID}")
                        self.assertEqual(server.lines, [f"{method} {prefix}/assemblies/{ID}"])

    def test_redirects_stay_on_the_same_origin(self):
        with RawServer() as other:
            locations = {}
            with RawServer(
                lambda method, target: (200, {}, {"ok": "MOVED"})
                if target.startswith("/moved")
                else (307, {"Location": locations["next"]}, {})
            ) as server:
                client = Transloadit("key", "secret", service=server.url)
                url = f"{server.url}/assemblies/{ID}"
                host = server.url[len("http://"):]
                for method, call in self.calls(client):
                    for location in ("/moved", f"{server.url}/moved", f"//{host}/moved"):
                        with self.subTest(method=method, location=location):
                            del server.requests[:]
                            locations["next"] = location
                            self.assertEqual(call(assembly_url=url).data["ok"], "MOVED")
                            self.assertEqual(
                                server.lines, [f"{method} /assemblies/{ID}", f"{method} /moved"]
                            )

                    for location in (
                        f"{other.url}/moved",
                        f"//{other.url[len('http://'):]}/moved",
                        f"https://{host}/moved",
                        f"http://localhost:{host.split(':')[1]}/moved",
                        f"{server.url}@{other.url[len('http://'):]}/moved",
                        f"{other.url}\\@{host}/moved",
                        f"{server.url}0/moved",
                    ):
                        with self.subTest(method=method, location=location):
                            del server.requests[:]
                            locations["next"] = location
                            with self.assertRaisesRegex(ValueError, "redirect"):
                                call(assembly_url=url)
                            self.assertEqual(server.lines, [f"{method} /assemblies/{ID}"])
                self.assertEqual(other.requests, [])

    def test_a_redirect_after_a_redirect_is_checked_too(self):
        with RawServer() as other:
            with RawServer(
                lambda method, target: (
                    307,
                    {"Location": f"{other.url}/x" if target.startswith("/moved") else "/moved"},
                    {},
                )
            ) as server:
                client = Transloadit("key", "secret", service=server.url)
                with self.assertRaisesRegex(ValueError, "redirect"):
                    client.cancel_assembly(assembly_url=f"{server.url}/assemblies/{ID}")
                self.assertEqual(server.lines, [f"DELETE /assemblies/{ID}", "DELETE /moved"])
            self.assertEqual(other.requests, [])


class AssemblyFlowTest(unittest.TestCase):
    def run_flow(self, assembly_url=None, **options):
        """Create an Assembly with one file at a local API that needs two polls."""
        polls = []

        def respond(method, target):
            status = {
                "assembly_ssl_url": assembly_url or f"{server.url}/assemblies/{ID}",
                "tus_url": f"{server.url}/resumable/files/",
                "info": {"retryIn": 0},
            }
            if target == "/resumable/files/":
                return 201, {"Location": f"{server.url}/resumable/files/1"}, {}
            if method == "PATCH":
                return 204, {"Upload-Offset": "5"}, {}
            if method == "GET":
                polls.append(target)
            status["ok"] = "ASSEMBLY_COMPLETED" if len(polls) == 2 else "ASSEMBLY_EXECUTING"
            return 200, {}, status

        with RawServer(respond) as server:
            assembly = Transloadit("key", "secret", service=server.url).new_assembly()
            file_stream = io.BytesIO(b"hello")
            file_stream.name = "hello.txt"
            assembly.add_file(file_stream)
            try:
                return assembly.create(wait=True, **options).data["ok"], server.lines
            except ValueError:
                return "ValueError", server.lines

    def test_create_and_wait(self):
        polls = [f"GET /assemblies/{ID}"] * 2
        self.assertEqual(
            self.run_flow(resumable=False),
            ("ASSEMBLY_COMPLETED", ["POST /assemblies"] + polls),
        )
        self.assertEqual(
            self.run_flow(),
            (
                "ASSEMBLY_COMPLETED",
                ["POST /assemblies", "POST /resumable/files/", "PATCH /resumable/files/1"] + polls,
            ),
        )

    def test_outside_url_in_a_response_is_refused(self):
        with RawServer() as other:
            url = f"{other.url}/assemblies/{ID}"
            for resumable in (True, False):
                with self.subTest(resumable=resumable):
                    self.assertEqual(
                        self.run_flow(url, resumable=resumable),
                        ("ValueError", ["POST /assemblies"]),
                    )
            self.assertEqual(other.requests, [])
