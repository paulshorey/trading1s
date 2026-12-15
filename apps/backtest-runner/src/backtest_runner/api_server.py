"""HTTP routing and handlers for the local OHLCV-1s and archive research API."""

from __future__ import annotations

import json
from functools import cache
from urllib.parse import parse_qs, urlsplit

from .bar_archive import jobs
from .databento_common import ROOT
from .json_server import JsonHandler

WRITE_HEADER = "X-Research-Client"


@cache
def chart_archive():
    from .signal_chart import ChartArchive

    return ChartArchive(ROOT / "data/research", warm=True)


@cache
def chart_ledgers():
    from .chart_overlays import Ledgers

    return Ledgers(ROOT / "data/research")


def signals_route(name, params):
    """Read-only chart data. Every range is UTC seconds."""

    def one(key):
        return params[key][0]

    if name not in ("catalog", "timeline", "session", "window", "events", "runs", "trades"):
        raise FileNotFoundError("Unknown signal route")
    chart = chart_archive()
    if name == "catalog":
        return chart.catalog()
    if name == "trades":
        return chart_ledgers().trades(one("run"), one("variant"))
    product = one("product")
    if name == "timeline":
        return chart.timeline(product)
    if name == "runs":
        return chart_ledgers().catalog(product)
    if name == "session":
        return chart.selection(product, one("day"))
    start, end = int(one("start")), int(one("end"))
    if name == "events":
        from .chart_overlays import EVENT_LIMIT, events

        chart.timeline(product)  # Only products with published sessions have a chart.
        return events(product, start, end, min(EVENT_LIMIT, int(params.get("limit", ["200"])[0])))
    return chart.window(product, one("symbol"), start, end, int(one("step")))


@cache
def panel_charts():
    from .panel_chart import PanelCharts

    return PanelCharts(ROOT / "data/research/panel")


def studies_dir():
    return ROOT / "data/research/studies"


def panel_route(name, params, method="GET"):
    """Chart data from the research panel. Every range is UTC seconds. Only `outcomes`
    writes: it records the look it serves, so it answers POST alone."""

    def one(key):
        return params[key][0]

    def names(key):
        return [name for name in params.get(key, [""])[0].split(",") if name]

    def maybe(key, kind=str):
        return kind(params[key][0]) if key in params else None

    charts = panel_charts()
    if method not in ("GET", "POST") or (method == "POST") != (name == "outcomes"):
        raise FileNotFoundError("Unknown panel route")
    if name == "catalog":
        return charts.catalog()
    if name == "outcomes":
        from .panel_find import outcomes

        revision, read = maybe("revision"), maybe("read")
        if not revision or not read:
            raise ValueError("Send revision and read to record a look")
        return outcomes(
            charts,
            names("products"),
            one("where"),
            params.get("span", ["play"])[0],
            params.get("entry", ["next_open"])[0],
            revision=revision,
            read=read,
        )
    if name not in ("timeline", "window", "events", "pivots", "find", "studies", "trace"):
        raise FileNotFoundError("Unknown panel route")
    product = one("product")
    if name == "timeline":
        return charts.timeline(product)
    if name == "studies":
        from .study_traces import list_studies

        return list_studies(charts, product, studies_dir(), maybe("revision"))
    if name == "find":
        return charts.find(
            product, one("where"), maybe("after", int), maybe("before", int), maybe("revision")
        )
    start, end = int(one("start")), int(one("end"))
    if name == "trace":
        from .study_traces import DEFAULT_DECISION_LIMIT, load_trace

        return load_trace(
            charts,
            product,
            one("run"),
            start,
            end,
            studies_dir(),
            maybe("revision"),
            int(params.get("limit", [str(DEFAULT_DECISION_LIMIT)])[0]),
            maybe("digest"),
        )
    if name == "events":
        return charts.events(product, start, end, int(params.get("limit", ["200"])[0]))
    if name == "pivots":
        return charts.pivots(
            product,
            start,
            end,
            int(one("frame")),
            int(params.get("limit", ["400"])[0]),
            params.get("revision", [None])[0],
        )
    return charts.window(
        product,
        start,
        end,
        int(one("step")),
        names("columns"),
        names("labels"),
        params.get("revision", [None])[0],
        maybe("where"),
    )


class BarHandler(JsonHandler):
    # Only BarHandler exposes DELETE (for `/api/seconds/annotations`); legacy JsonHandler stays
    # GET/POST only.
    do_DELETE = JsonHandler.dispatch

    def route(self):
        url = urlsplit(self.path)
        path = url.path
        if self.command == "DELETE" and path != "/api/seconds/annotations":
            raise FileNotFoundError("Unknown OHLCV route")
        if self.command == "GET" and path == "/api/catalog":
            return jobs()
        if self.command == "GET" and path == "/api/health":
            return {"status": "ok", "schema": "ohlcv-1s"}
        if self.command == "GET" and path == "/api/seconds/audit":
            from . import second_audit

            return second_audit.audit_route(parse_qs(url.query, max_num_fields=8))
        if path.startswith("/api/seconds/"):
            from .second_data import route

            body = None
            if self.command in ("POST", "DELETE"):
                if self.headers.get(WRITE_HEADER) != "research-web":
                    raise ValueError(f"Send {WRITE_HEADER}: research-web to modify annotations")
                if self.command == "POST":
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 < size <= 65536:
                        raise ValueError("Request body must be between 1 and 65536 bytes")
                    body = json.loads(self.rfile.read(size))
            return route(
                path.removeprefix("/api/seconds/"),
                parse_qs(url.query, max_num_fields=24),
                method=self.command,
                body=body,
            )
        # Historical explorer endpoints serve the explicit archive routes.
        if self.command == "GET" and path.startswith("/api/signals/"):
            return signals_route(
                path.removeprefix("/api/signals/"), parse_qs(url.query, max_num_fields=8)
            )
        if path.startswith("/api/panel/"):
            # A custom header needs a CORS preflight, which this server never grants, so
            # another site's page cannot record looks through a visitor's browser.
            if self.command == "POST" and self.headers.get(WRITE_HEADER) != "research-web":
                raise ValueError(f"Send {WRITE_HEADER}: research-web to record a look")
            return panel_route(
                path.removeprefix("/api/panel/"),
                parse_qs(url.query, max_num_fields=10),
                self.command,
            )
        if self.command == "GET" and path == "/api/inventory":
            from .inventory import inventory

            return inventory()
        raise FileNotFoundError("Unknown OHLCV route")
