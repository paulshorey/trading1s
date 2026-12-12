"""Public entry points for the OHLCV research workspace."""

import argparse
import json
import os
from datetime import date
from functools import cache
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from databento import BentoError

from .bar_archive import contract_day, jobs
from .databento_common import DAY_NS, ROOT, to_ns
from .json_server import JsonHandler, serve_json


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


WRITE_HEADER = "X-Research-Client"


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
    if (method == "POST") != (name == "outcomes"):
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
    def route(self):
        url = urlparse(self.path)
        path = url.path
        if self.command == "GET" and path == "/api/catalog":
            return jobs()
        if self.command == "GET" and path == "/api/health":
            return {"status": "ok", "schema": "ohlcv-1s"}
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
                parse_qs(url.query, max_num_fields=16),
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


def main() -> None:
    parser = argparse.ArgumentParser(prog="research", description="Databento OHLCV-1s research")
    sub = parser.add_subparsers(dest="command", required=True)
    catalog = sub.add_parser("catalog", help="List bar jobs and requested UTC ranges")
    catalog.add_argument("--verify", action="store_true", help="Verify manifest SHA-256 digests")
    seconds = sub.add_parser("seconds", help="Build the canonical one-second dataset")
    seconds.add_argument("sources", nargs="+", type=Path)
    seconds.add_argument("--output", type=Path, default=ROOT / "data/research/seconds")
    seconds.add_argument("--through", type=date.fromisoformat)
    for name, help_text in (
        ("second-study", "Export pinned canonical examples and outcomes"),
        ("second-fit", "Fit and evaluate a model on pinned canonical examples"),
        ("second-replay", "Replay a frozen rule on pinned canonical decisions"),
    ):
        run = sub.add_parser(name, help=help_text)
        run.add_argument("spec", type=Path)
        run.add_argument("output", type=Path)
        run.add_argument("--store", type=Path, default=ROOT / "data/research/seconds")
        if name == "second-fit":
            run.add_argument("--test-start", type=date.fromisoformat, required=True)
    inspect_cmd = sub.add_parser(
        "second-inspect",
        help="Inspect a UTC timestamp, window, or pasted /signals/# URL on one-second decisions",
    )
    inspect_cmd.add_argument("--url", help="Pasted /signals/#... explorer URL or hash")
    inspect_cmd.add_argument("--product", help="Product symbol, e.g. GC")
    inspect_cmd.add_argument("--start", help="Window start (UTC ISO timestamp or epoch seconds)")
    inspect_cmd.add_argument("--end", help="Window end (UTC ISO timestamp or epoch seconds)")
    inspect_cmd.add_argument(
        "--at", help="Focus decision second (UTC ISO timestamp or epoch seconds)"
    )
    inspect_cmd.add_argument(
        "--span",
        type=int,
        default=900,
        help="Default half-window around --at when --start/--end are omitted (seconds)",
    )
    inspect_cmd.add_argument("--step", type=int, help="Optional chart bucket step in seconds")
    inspect_cmd.add_argument("--candle", choices=("display", "1m", "1h"), help="Candle mode")
    inspect_cmd.add_argument("--columns", help="Comma-separated input names")
    inspect_cmd.add_argument("--where", help="Optional condition string, e.g. 'rsi_15 < 35'")
    inspect_cmd.add_argument("--series", action="store_true", help="Include sampled series rows")
    inspect_cmd.add_argument("--max-rows", type=int, default=120)
    inspect_cmd.add_argument("--format", choices=("markdown", "json"), default="markdown")
    inspect_cmd.add_argument("--store", type=Path, default=ROOT / "data/research/seconds")

    find_cmd = sub.add_parser(
        "second-find",
        help="Find stretches where a condition holds on eligible one-second decisions",
    )
    find_cmd.add_argument("product")
    find_cmd.add_argument("--where", required=True, help="Condition clauses, e.g. 'rsi_15 < 35'")
    find_cmd.add_argument("--start-day", help="First clearing date YYYY-MM-DD")
    find_cmd.add_argument("--end-day", help="Last clearing date YYYY-MM-DD")
    find_cmd.add_argument("--limit", type=int, default=50)
    find_cmd.add_argument("--store", type=Path, default=ROOT / "data/research/seconds")

    ann_cmd = sub.add_parser(
        "second-annotations",
        help="List or generalize tagged developer pattern annotations",
    )
    ann_cmd.add_argument("action", choices=("list", "compare"))
    ann_cmd.add_argument("--product", help="Filter by product")
    ann_cmd.add_argument("--tag", help="Pattern tag (required for compare)")
    ann_cmd.add_argument("--columns", help="Comma-separated columns to compare")
    ann_cmd.add_argument("--lookback", type=int, default=300, help="Lookback delta window (s)")
    ann_cmd.add_argument("--format", choices=("markdown", "json"), default="markdown")
    ann_cmd.add_argument("--file", type=Path, help="Path to annotations JSONL file")
    ann_cmd.add_argument("--store", type=Path, default=ROOT / "data/research/seconds")
    audit = sub.add_parser("audit-day", help="Check native records for one outright and UTC day")
    audit.add_argument("product")
    audit.add_argument("contract")
    audit.add_argument("day", type=date.fromisoformat)
    activity = sub.add_parser(
        "audit-activity", help="Report observed outright bar seconds and gaps as JSON Lines"
    )
    activity.add_argument("product")
    activity.add_argument("first", type=date.fromisoformat, help="First UTC date (inclusive)")
    activity.add_argument("end_exclusive", type=date.fromisoformat, help="End UTC date (exclusive)")
    activity.add_argument("--min-gap-seconds", type=int, default=900)
    activity.add_argument(
        "--edition", type=Path, help="Compare all scheduled segments in a dated reference edition"
    )
    pilot = sub.add_parser(
        "session-pilot", help="Build and verify a GC month or the 2021 benchmark"
    )
    pilot.add_argument("month", help="Trade month YYYY-MM or benchmark year 2021")
    pilot.add_argument("output", type=Path)
    view = sub.add_parser(
        "decision-view", help="Build and verify selected-delivery native decisions"
    )
    view.add_argument("source", type=Path)
    view.add_argument("output", type=Path)
    indicators = sub.add_parser(
        "indicator-view", help="Join native RSI and ATR to native decisions"
    )
    for name in ("source", "decisions", "output"):
        indicators.add_argument(name, type=Path)
    pivots = sub.add_parser("pivot-view", help="Build per-delivery close-confirmed native pivots")
    pivots.add_argument("source", type=Path)
    pivots.add_argument("output", type=Path)
    edition = sub.add_parser(
        "session-edition", help="Build dated, evidence-backed product sessions"
    )
    edition.add_argument("edition", type=Path)
    edition.add_argument("output", type=Path)
    reference = sub.add_parser(
        "reference-sessions", help="Build monthly native partitions on the reference calendar"
    )
    reference.add_argument("product")
    reference.add_argument("start", type=date.fromisoformat)
    reference.add_argument("end", type=date.fromisoformat)
    reference.add_argument("output", type=Path)
    reference.add_argument(
        "--verify-windows",
        action="store_true",
        help="Check every bulk window against per-second replay",
    )
    clocks = sub.add_parser(
        "reference-clocks", help="Publish edition-pinned clocks for a verified source"
    )
    clocks.add_argument("source", type=Path)
    clocks.add_argument("output", type=Path)
    features = sub.add_parser("feature-view", help="Publish or resume per-delivery native features")
    features.add_argument("output", type=Path)
    features.add_argument("sources", type=Path, nargs="+")
    features.add_argument("--through", type=date.fromisoformat)
    simulation = sub.add_parser(
        "simulate-gc-2021",
        help="Replay the fixed price, RSI and volume policies on verified GC bars",
    )
    structure = sub.add_parser(
        "structure-gc-2021", help="Publish structure inputs for the historical three-frame GC study"
    )
    structure.add_argument("output", type=Path)
    structure.add_argument("--data-root", type=Path, default=ROOT / "data/research")
    prepare = sub.add_parser(
        "prepare-gc-year", help="Build verified annual GC source and decision views"
    )
    prepare.add_argument("year", type=int)
    prepare.add_argument("root", type=Path)
    compare = sub.add_parser(
        "compare-gc-continuous",
        help="Compare pivot distance and RSI change on matching development rows",
    )
    compare.add_argument("root", type=Path, help="Directory populated by prepare-gc-year")
    compare.add_argument("output", type=Path)
    compare.add_argument("--years", nargs="+", type=int, default=[2020, 2022])
    compare.add_argument("--distance", choices=("on", "off", "both"), default="both")
    compare.add_argument("--rsi-change", choices=("on", "off", "both"), default="both")
    compare.add_argument(
        "--every-second",
        action="store_true",
        help="Verify sparse execution against a full second-by-second run",
    )
    load = sub.add_parser("load-structure", help="Load a sealed annual dataset into trading1s")
    load.add_argument("manifest", type=Path)
    simulation.add_argument(
        "--structure", type=Path, help="Compare breach and RSI timeframe filters"
    )
    simulation.add_argument(
        "--frame-prices",
        action="store_true",
        help="Compare unanimity of price, RSI and both on every timeframe",
    )
    simulation.add_argument("--calendar-clocks", type=Path, help="Sealed reference clock manifest")
    simulation.add_argument(
        "--calendar-policy",
        action="store_true",
        help="Compare the fixed release and close entry filter",
    )
    simulation.add_argument("output", type=Path)
    simulation.add_argument("--data-root", type=Path, default=ROOT / "data/research")
    simulation.add_argument("--start", type=date.fromisoformat, default=date(2021, 1, 1))
    simulation.add_argument("--end", type=date.fromisoformat, default=date(2021, 12, 31))
    simulation.add_argument("--slippage-ticks", type=int, default=1, help="Adverse ticks per fill")
    simulation.add_argument("--fee-cents", type=int, default=250, help="Assumed USD cents per fill")
    calendar = sub.add_parser(
        "calendar", help="Check, print or store the reference calendar of sessions and events"
    )
    calendar.add_argument("action", choices=("check", "sessions", "events", "load"))
    calendar.add_argument("--product", help="Product root, required for sessions")
    calendar.add_argument(
        "--start", type=date.fromisoformat, help="First trade date (default: the files' first)"
    )
    calendar.add_argument(
        "--end", type=date.fromisoformat, help="Last trade date (default: the files' last)"
    )
    calendar.add_argument("--event", action="append", default=[], help="Limit events by name")
    panel = sub.add_parser("panel", help="Build the historical minute-resolution research panel")
    panel.add_argument("products", nargs="+")
    panel.add_argument("--period", choices=("development", "confirmation"), default="development")
    panel.add_argument("--start", type=date.fromisoformat)
    panel.add_argument("--end", type=date.fromisoformat)
    panel.add_argument("--out", type=Path)
    panel.add_argument("--purpose", default="", help="Required for a confirmation-period read")
    study = sub.add_parser("study", help="Run an exploration study on the historical minute panel")
    study.add_argument(
        "name",
        choices=(
            "cost",
            "screen",
            "events",
            "volatility",
            "bracket",
            "direction",
            "spreads",
            "robustness",
            "combine",
        ),
    )
    study.add_argument("products", nargs="+")
    study.add_argument("--horizon", type=int, help="Label horizon in scheduled minutes")
    study.add_argument("--archive", type=Path, help="Top-of-book archive for `spreads`")
    study.add_argument("--entry", choices=("close", "next_open"), help="Entry price")
    study.add_argument("--cost", choices=("base", "spread"), help="Cost model")
    study.add_argument("--stops", choices=("level", "gap"), help="Stop fill for `bracket`")
    study.add_argument("--offset", type=int, help="First decision row for `bracket`")
    study.add_argument("--seed", type=int, help="Model random state for `bracket`")
    study.add_argument(
        "--inputs-of",
        nargs="+",
        help="Products whose shared inputs are the only ones `bracket` uses",
    )
    study.add_argument(
        "--rules", nargs="+", help="Side rules `combine` searches instead of the switched-on ones"
    )
    study.add_argument("--votes", action="store_true", help="Add majorities of three to `combine`")
    study.add_argument("--draws", type=int, help="Noise-band repetitions for `combine`")
    study.add_argument(
        "--list",
        action="store_true",
        help="Print the `combine` search without reading any panel or outcome",
    )
    study.add_argument("--panels", type=Path, help="Folder holding the built panels")
    study.add_argument("--out", type=Path)
    archive_ev = sub.add_parser(
        "archive-evidence",
        help="Idempotently copy published study summaries into the SHA-256 evidence archive",
    )
    archive_ev.add_argument("--out", type=Path, help="Studies directory")
    serve = sub.add_parser("serve", help="Serve the local bar catalog")
    serve.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    try:
        if args.command == "seconds":
            from .second_archive import build

            print(build(args.sources, args.output, str(args.through) if args.through else None))
            return
        if args.command == "second-fit":
            from .second_fit import run

            print(run(args.store, args.spec, args.output, test_start=args.test_start))
            return
        if args.command in ("second-study", "second-replay"):
            from .second_study import run

            print(run(args.store, args.spec, args.output, replay=args.command == "second-replay"))
            return
        if args.command == "second-inspect":
            from . import second_inspect

            parsed = second_inspect.parse_explorer_url(args.url) if args.url else {}
            product = args.product or parsed.get("product")
            if not product:
                raise ValueError("Provide --url or --product")
            at = second_inspect.parse_utc(args.at) if args.at else parsed.get("at")
            start = second_inspect.parse_utc(args.start) if args.start else parsed.get("start")
            end = second_inspect.parse_utc(args.end) if args.end else parsed.get("end")
            if start is None or end is None:
                if at is None:
                    raise ValueError("Provide --url, --at, or both --start and --end")
                start = at - args.span if start is None else start
                end = at + args.span if end is None else end
            columns = (
                [c.strip() for c in args.columns.split(",") if c.strip()]
                if args.columns is not None
                else (
                    parsed["columns"] if parsed.get("columns") is not None else ["rsi_15", "mom_60"]
                )
            )
            report = second_inspect.inspect_window(
                args.store,
                product,
                start,
                end,
                columns,
                at=at,
                step=args.step if args.step is not None else parsed.get("step"),
                candle=args.candle or parsed.get("candle") or "1m",
                pins=parsed.get("pins"),
                where=args.where if args.where is not None else parsed.get("where"),
                include_series=args.series,
                max_rows=args.max_rows,
            )
            if args.format == "markdown":
                print(second_inspect.format_inspect_markdown(report), end="")
            else:
                print(json.dumps(report, indent=2))
            return
        if args.command == "second-find":
            from . import second_inspect

            found = second_inspect.find_condition(
                args.store,
                args.product,
                args.where,
                start_day=args.start_day,
                end_day=args.end_day,
                limit=args.limit,
            )
            print(json.dumps(found, indent=2))
            return
        if args.command == "second-annotations":
            from . import second_inspect

            ann_file = args.file or second_inspect.ANNOTATIONS
            if args.action == "list":
                print(
                    json.dumps(
                        second_inspect.list_annotations(
                            ann_file, product=args.product, tag=args.tag
                        ),
                        indent=2,
                    )
                )
                return
            if not args.tag:
                raise ValueError("Provide --tag for second-annotations compare")
            cols = (
                [c.strip() for c in args.columns.split(",") if c.strip()] if args.columns else None
            )
            comp = second_inspect.compare_annotations(
                args.store,
                args.tag,
                path=ann_file,
                product=args.product,
                columns=cols,
                lookback_seconds=args.lookback,
            )
            if args.format == "markdown":
                print(comp["markdown"], end="")
            else:
                print(json.dumps(comp, indent=2))
            return
        if args.command == "audit-activity":
            from .activity_audit import activity_report

            for record in activity_report(
                args.product, args.first, args.end_exclusive, args.min_gap_seconds, args.edition
            ):
                print(json.dumps(record))
            return
        if args.command == "serve":
            serve_json(args.port, BarHandler)
            return
        if args.command == "archive-evidence":
            from . import studies

            print(json.dumps(studies.archive_evidence(args.out or studies.STUDIES), indent=2))
            return
        if args.command == "study":
            from . import panel as research
            from . import studies

            options = {
                k: v
                for k, v in (
                    ("horizon", args.horizon),
                    ("entry", args.entry),
                    ("cost_model", args.cost),
                    ("stops", args.stops),
                    ("offset", args.offset),
                    ("seed", args.seed),
                    ("inputs_of", args.inputs_of),
                )
                if v is not None
            }
            # Decisions are sampled every 15 scheduled minutes; a negative row would wrap
            # around to the panel's end.
            if args.offset is not None and not 0 <= args.offset < 15:
                raise ValueError("Give an --offset from 0 to 14")
            # Refused before any study starts: `--list` must never run one.
            combine_only = args.rules or args.votes or args.draws is not None or args.list
            if combine_only and args.name != "combine":
                raise ValueError("--rules, --votes, --draws and --list belong to `combine`")
            if args.name == "robustness":
                from . import robustness

                if options or args.archive:
                    raise ValueError(
                        "The robustness study takes no study options: its runs are declared"
                    )
                found = robustness.run(
                    args.products, args.panels or research.PANELS, args.out or studies.STUDIES
                )
                print(json.dumps(found, indent=2))
                return
            if args.name == "combine":
                from . import combine

                if set(options) - {"horizon"} or args.archive:
                    raise ValueError("The combine study takes --horizon, --rules, --votes, --draws")
                if args.votes:
                    options["votes"] = True
                if args.draws is not None:
                    options["draws"] = args.draws
                if args.list:
                    print(json.dumps(combine.plan(args.rules, **options), indent=2))
                    return
                found = combine.run(
                    args.products,
                    args.panels or research.PANELS,
                    args.out or studies.STUDIES,
                    rule_ids=args.rules,
                    **options,
                )
                print(json.dumps(found, indent=2))
                return
            if args.name == "spreads":
                if not args.archive:
                    raise ValueError("Give --archive for the spreads study")
                options = {"archive": str(args.archive)}
            found = studies.run(
                args.name,
                args.products,
                args.panels or research.PANELS,
                args.out or studies.STUDIES,
                **options,
            )
            print(json.dumps(found, indent=2))
            return
        if args.command == "panel":
            from . import panel as research

            root = args.out or research.PANELS
            built = [
                research.build(p, args.period, args.start, args.end, root, args.purpose)
                for p in args.products
            ]
            research.add_peers([b["folder"] for b in built])
            # `latest` serves the newest manifest. A panel already published under the
            # requested identity is returned unchanged, so mark the reported ones now, all
            # under the publishing lock so a concurrent command cannot leave a mix: the
            # panels this command reports are the ones the next study and the explorer read.
            # One that is already the latest is left alone, so an open explorer keeps it.
            with research._publishing(root):
                for b in built:
                    folder = Path(b["folder"])
                    if (
                        research.latest(b["product"], args.period, root).folder.resolve()
                        != folder.resolve()
                    ):
                        os.utime(folder / "manifest.json")
            shown = ("product", "folder", "panel_id", "rows", "clearing_dates", "rolls")
            print(json.dumps([{k: b[k] for k in shown} for b in built], indent=2))
            return
        if args.command == "calendar":
            from strategy_core.reference_calendar import FIRST, LAST

            args.start, args.end = args.start or FIRST, args.end or LAST
            if args.start > args.end:
                raise ValueError(f"The range {args.start}..{args.end} is reversed")
        if args.command == "calendar" and args.action in ("sessions", "events"):
            from . import calendar_store

            if args.action == "sessions" and not args.product:
                raise ValueError("Give --product for calendar sessions")
            found = (
                calendar_store.session_rows(args.product, args.start, args.end)
                if args.action == "sessions"
                else calendar_store.event_rows(args.start, args.end, args.product, args.event)
            )
            for record in found:
                print(json.dumps(record))
            return
        if args.command == "calendar":
            from . import calendar_store

            if args.action == "check":
                result = calendar_store.summary(args.start, args.end)
                if result["problems"]:
                    print(json.dumps(result, indent=2))
                    raise ValueError(
                        f"The reference calendar has {len(result['problems'])} problems"
                    )
            else:
                from .db import connect, migrate

                with connect() as conn:
                    migrate(conn)
                    result = calendar_store.load(conn, args.start, args.end)
        elif args.command == "structure-gc-2021":
            from .structure_archive import publish

            result = publish(args.data_root, args.output)
        elif args.command == "prepare-gc-year":
            from .continuous_comparison import prepare

            result = prepare(args.year, args.root)
        elif args.command == "compare-gc-continuous":
            from .continuous_comparison import compare

            result = compare(
                args.root,
                args.output,
                args.years,
                args.distance,
                args.rsi_change,
                every_second=args.every_second,
            )
        elif args.command == "load-structure":
            from .structure_store import load

            result = load(args.manifest)
        elif args.command == "simulate-gc-2021":
            from strategy_core.bar_simulator import Assumptions

            from .bar_simulation import simulate

            result = simulate(
                args.data_root,
                args.output,
                args.start,
                args.end,
                Assumptions(slippage_ticks=args.slippage_ticks, fee_cents=args.fee_cents),
                structure_manifest=args.structure,
                frame_prices=args.frame_prices,
                calendar_manifest=args.calendar_clocks,
                calendar_policy=args.calendar_policy,
            )
        elif args.command == "reference-clocks":
            from .reference_clocks import publish

            result = publish(args.source, args.output)
        elif args.command == "reference-sessions":
            from .reference_source import build_reference

            result = build_reference(
                args.product, args.start, args.end, args.output, args.verify_windows
            )
        elif args.command == "session-edition":
            from .session_pilot import build_edition

            result = build_edition(args.edition, args.output)
        elif args.command == "feature-view":
            from .feature_archive import build_features

            result = build_features(
                args.sources, args.output, args.through.isoformat() if args.through else None
            )
        elif args.command == "pivot-view":
            from .pivot_view import build_pivots

            result = build_pivots(args.source, args.output)
        elif args.command == "indicator-view":
            from .indicator_view import build_indicators

            result = build_indicators(args.source, args.decisions, args.output)
        elif args.command == "decision-view":
            from .decision_view import build_view

            result = build_view(args.source, args.output)
        elif args.command == "session-pilot":
            from .session_pilot import build

            result = build(args.month, args.output)
        elif args.command == "catalog":
            result = jobs(verify=args.verify)
        else:
            start = to_ns(args.day.isoformat())
            matches = [
                job
                for job in jobs()
                if job["product"] == args.product
                and to_ns(job["start"]) <= start
                and start + DAY_NS <= to_ns(job["end_exclusive"])
            ]
            if len(matches) != 1:
                raise ValueError(
                    f"Expected one job covering the full UTC day {args.day} for "
                    f"{args.product}, found {len(matches)}"
                )
            job = matches[0]
            condition_file = Path(job["file"]).parent / "condition.json"
            conditions = json.loads(condition_file.read_text())
            condition = next(
                (row["condition"] for row in conditions if row["date"] == str(args.day)), "unknown"
            )
            if condition not in ("available", "degraded"):
                raise ValueError(
                    f"Dataset condition for {args.day} in {job['job_id']}: {condition}"
                )
            rows = volume = 0
            for batch in contract_day(job, args.contract, args.day):
                rows += len(batch)
                volume += int(batch["volume"].sum())
            result = {
                "dataset_condition": condition,
                "job_id": job["job_id"],
                "contract": args.contract,
                "utc_day": str(args.day),
                "observed_seconds": rows,
                "volume": volume,
            }
        print(json.dumps(result, indent=2))
    except (BentoError, OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
        parser.exit(1, f"Error: {error}\n")
