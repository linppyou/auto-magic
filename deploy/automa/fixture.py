"""Read-only fixture. No upload, general file serving, command or submission endpoint."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from .package import HOST, PORT, PREVIEW, SOURCE

CONTROL = "/auto-magic/control"


def form_html() -> bytes:
    page = (SOURCE / "form.html").read_text("utf-8")
    script = (SOURCE / "form.js").read_text("utf-8")
    return (
        page.replace('<script src="form.js"></script>', f"<script>{script}</script>").replace(
            '<script src="contentScript.bundle.js"></script>', ""
        )
    ).encode()


class FormHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.headers.get("Host") != f"{HOST}:{self.server.server_port}":
            return self.send_error(403)
        if self.path not in (PREVIEW, CONTROL):
            return self.send_error(404)
        page = form_html()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(page)

    def do_POST(self):
        self.server.writes += 1
        self.send_error(405)


@contextmanager
def serve(port=PORT):
    with ThreadingHTTPServer((HOST, port), FormHandler) as server:
        server.writes = 0
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()
