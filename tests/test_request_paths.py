import unittest

from transloadit.client import Transloadit

from .raw_server import RawServer

ALLOWED = "azAZ09-._~!$&'()*+,;=:@"

SEGMENTS = {
    "abcdef12345": "abcdef12345",
    ALLOWED: ALLOWED,
    "a/b": "a%2Fb",
    "/": "%2F",
    "../bill": "..%2Fbill",
    "a/../b": "a%2F..%2Fb",
    "a?b=c": "a%3Fb=c",
    "a#b": "a%23b",
    "a\\b": "a%5Cb",
    "100%": "100%25",
    "a%2Fb": "a%252Fb",
    "%41": "%2541",
    "%252e": "%25252e",
    "a%2e": "a%252e",
    "...": "...",
    "a b\r\n\t\x00": "a%20b%0D%0A%09%00",
    '"<>[]^`{|}': "%22%3C%3E%5B%5D%5E%60%7B%7C%7D",
    "é€😀": "%C3%A9%E2%82%AC%F0%9F%98%80",
    123: "123",
}

REFUSED = ["", ".", "..", "%2e", "%2E", ".%2e", "%2E.", "%2e%2E", "\ud800"]

METHODS = {
    "get_assembly": ("GET", "assemblies", lambda c, id_: c.get_assembly(assembly_id=id_)),
    "cancel_assembly": ("DELETE", "assemblies", lambda c, id_: c.cancel_assembly(assembly_id=id_)),
    "get_template": ("GET", "templates", lambda c, id_: c.get_template(id_)),
    "update_template": ("PUT", "templates", lambda c, id_: c.update_template(id_, {"name": "a"})),
    "delete_template": ("DELETE", "templates", lambda c, id_: c.delete_template(id_)),
}


class RequestPathsTest(unittest.TestCase):
    def assert_sent(self, cases, names):
        for base_path in ("", "/base"):
            with RawServer() as server:
                client = Transloadit("key", "secret", service=server.url + base_path)
                for name in names:
                    method, resource, call = METHODS[name]
                    for id_, segment in cases.items():
                        with self.subTest(name=name, id=id_, base_path=base_path):
                            del server.requests[:]
                            call(client, id_)
                            self.assertEqual(
                                server.lines, [f"{method} {base_path}/{resource}/{segment}"]
                            )

    def assert_refused(self, ids, names):
        with RawServer() as server:
            client = Transloadit("key", "secret", service=server.url)
            for name in names:
                for id_ in ids:
                    with self.subTest(name=name, id=id_):
                        with self.assertRaises(ValueError):
                            METHODS[name][2](client, id_)
            self.assertEqual(server.requests, [])

    def test_ids_are_sent_as_one_segment(self):
        self.assert_sent(SEGMENTS, METHODS)

    def test_ids_that_are_no_segment_are_refused(self):
        self.assert_refused(REFUSED + [None], METHODS)

    def test_builtin_templates_keep_their_slash(self):
        names = [name for name in METHODS if name.endswith("_template")]
        self.assert_sent(
            {
                "builtin/encode-hls-video@latest": "builtin/encode-hls-video@latest",
                "builtin/a/b?c": "builtin/a%2Fb%3Fc",
                "builtin/../a": "builtin/..%2Fa",
                "builtin": "builtin",
                "Builtin/a": "Builtin%2Fa",
            },
            names,
        )
        self.assert_refused([f"builtin/{id_}" for id_ in REFUSED], names)

    def test_builtin_is_not_special_for_assemblies(self):
        self.assert_sent({"builtin/a": "builtin%2Fa"}, ["get_assembly", "cancel_assembly"])

    def test_other_methods_keep_their_paths(self):
        with RawServer() as server:
            client = Transloadit("key", "secret", service=server.url)
            client.list_assemblies()
            client.list_templates()
            client.get_bill(9, 2017)
            client.new_template("a").create()
            client.new_assembly().create()
            self.assertEqual(
                server.lines,
                [
                    "GET /assemblies",
                    "GET /templates",
                    "GET /bill/2017-09",
                    "POST /templates",
                    "POST /assemblies",
                ],
            )
