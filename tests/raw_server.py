import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class RawServer:
    """
    Local HTTP server that records each request line and body as sent on the wire.

    'respond' receives (method, target) and returns (status, headers, data).
    """

    def __init__(self, respond=None):
        self.requests = []
        self.respond = respond or (lambda method, target: (200, {}, {"ok": "OK"}))
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                line = self.raw_requestline.decode("latin-1").rstrip("\r\n")
                method, target, _ = line.split(" ")
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("latin-1")
                outer.requests.append((method, target, body, dict(self.headers)))
                status, headers, data = outer.respond(method, target)
                payload = b"" if status == 204 else json.dumps(data).encode("utf-8")
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _handle

            def log_message(self, *args):
                pass

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}
        )

    @property
    def lines(self):
        """Method and path of each recorded request, without the query string."""
        return [f"{method} {target.split('?')[0]}" for method, target, _, _ in self.requests]

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *args):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
