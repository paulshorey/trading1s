"""Public entry points for the OHLCV research workspace."""

import argparse
import json
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .bar_archive import contract_day, jobs
from .catalog import to_ns
from .server import Handler


class BarHandler(Handler):
    def route(self):
        path = urlparse(self.path).path
        if self.command == "GET" and path == "/api/catalog":
            return jobs()
        if self.command == "GET" and path == "/api/health":
            return {"status": "ok", "schema": "ohlcv-1s"}
        raise FileNotFoundError("Unknown OHLCV route")


def main() -> None:
    parser = argparse.ArgumentParser(prog="research", description="Databento OHLCV-1s research")
    sub = parser.add_subparsers(dest="command", required=True)
    catalog = sub.add_parser("catalog", help="List bar jobs and requested UTC ranges")
    catalog.add_argument("--verify", action="store_true", help="Verify manifest SHA-256 digests")
    audit = sub.add_parser("audit-day", help="Check native records for one outright and UTC day")
    audit.add_argument("product")
    audit.add_argument("contract")
    audit.add_argument("day", type=date.fromisoformat)
    serve = sub.add_parser("serve", help="Serve the local bar catalog")
    serve.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    try:
        if args.command == "serve":
            with ThreadingHTTPServer(("127.0.0.1", args.port), BarHandler) as server:
                server.serve_forever()
            return
        if args.command == "catalog":
            result = jobs(verify=args.verify)
        else:
            start = to_ns(args.day.isoformat())
            matches = [
                job
                for job in jobs()
                if job["product"] == args.product
                and to_ns(job["start"]) <= start < to_ns(job["end_exclusive"])
            ]
            if len(matches) != 1:
                raise ValueError(
                    f"Expected one job for {args.product} on {args.day}, found {len(matches)}"
                )
            rows = volume = 0
            for batch in contract_day(matches[0], args.contract, args.day):
                rows += len(batch)
                volume += int(batch["volume"].sum())
            condition_file = Path(matches[0]["file"]).parent / "condition.json"
            conditions = json.loads(condition_file.read_text())
            condition = next(
                (row["condition"] for row in conditions if row["date"] == str(args.day)), "unknown"
            )
            result = {
                "dataset_condition": condition,
                "job_id": matches[0]["job_id"],
                "contract": args.contract,
                "utc_day": str(args.day),
                "observed_seconds": rows,
                "volume": volume,
            }
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        parser.exit(1, f"Error: {error}\n")
