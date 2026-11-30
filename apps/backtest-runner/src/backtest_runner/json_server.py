"""JSON transport for the loopback-only development API."""

import json
import logging
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class JsonHandler(BaseHTTPRequestHandler):
    failure_message = "Research API failed; check the server log"

    def reply(self, status: int, body) -> None:
        data = json.dumps(body, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def route(self):
        raise FileNotFoundError("Unknown route")

    def dispatch(self) -> None:
        try:
            self.reply(200, self.route())
        except FileNotFoundError:
            self.reply(404, {"error": "Resource not found"})
        except (ValueError, TypeError, KeyError) as error:
            self.reply(400, {"error": str(error)})
        except Exception:
            logging.exception("Research API failed")
            self.reply(500, {"error": self.failure_message})

    do_GET = do_POST = dispatch


def serve_json(port: int, handler: type[JsonHandler]) -> None:
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print(f"Research API: http://127.0.0.1:{server.server_port}", flush=True)
        with suppress(KeyboardInterrupt):
            server.serve_forever()
