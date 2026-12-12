"""JSON transport for the loopback-only development API."""

import gzip
import json
import logging
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Conflict(ValueError):
    """A request that clashes with one already recorded: answered with 409."""


class JsonHandler(BaseHTTPRequestHandler):
    failure_message = "Research API failed; check the server log"

    def reply(self, status: int, body) -> None:
        data = json.dumps(body, allow_nan=False, separators=(",", ":")).encode()
        compress = len(data) > 16384 and "gzip" in self.headers.get("Accept-Encoding", "")
        if compress:
            data = gzip.compress(data, compresslevel=1)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if compress:
            self.send_header("Content-Encoding", "gzip")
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
        except Conflict as error:
            self.reply(409, {"error": str(error)})
        except (ValueError, TypeError, KeyError) as error:
            self.reply(400, {"error": str(error)})
        except Exception:
            logging.exception("Research API failed")
            self.reply(500, {"error": self.failure_message})

    do_GET = do_POST = do_DELETE = dispatch


def serve_json(port: int, handler: type[JsonHandler]) -> None:
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print(f"Research API: http://127.0.0.1:{server.server_port}", flush=True)
        with suppress(KeyboardInterrupt):
            server.serve_forever()
