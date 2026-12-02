"""BLS release schedules (yearly archive pages) and Treasury auctions (Fiscal Data API)."""

import collections
import csv
import json
import re
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path.home() / "tmp_trading/calendar-build"
OUT = BASE / "out"
HEAD = ["event", "local_date", "local_time", "zone", "status", "precision", "source", "note"]
BLS = {
    "Employment Situation": "us_employment",
    "Consumer Price Index": "us_cpi",
    "Producer Price Index": "us_ppi",
    "Job Openings and Labor Turnover Survey": "us_jolts",
    "Employment Cost Index": "us_eci",
    "U.S. Import and Export Price Indexes": "us_import_prices",
    "Productivity and Costs": "us_productivity",
}


def write(name, rows):
    rows = sorted(set(map(tuple, rows)), key=lambda r: (r[1], r[2], r[0]))
    with (OUT / name).open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(HEAD)
        w.writerows(rows)
    c = collections.Counter((r[0], r[1][:4]) for r in rows)
    for e in sorted({r[0] for r in rows}):
        print(e, [c[(e, str(y))] for y in range(2010, 2028)])


rows = []
pages = json.load(open(BASE / "collected/us/bls-extract.json"))["pages"]
for page in pages:
    year = re.search(r"schedule/(\d{4})/", page["url"])[1]
    for line in open(BASE / "collected/us" / page["file"]):
        m = re.match(
            r"\|(\w+), (\w+ \d{1,2}, \d{4}) \|(\d{1,2}:\d{2} [AP]M) \|\*\*(.+?)\*\*(.*)\|", line
        )
        name = re.sub(r"\s*\([^)]*\)$", "", m[4]) if m else ""
        if name not in BLS:
            continue
        day = datetime.strptime(m[2], "%B %d, %Y").date()
        clock = datetime.strptime(m[3], "%I:%M %p").strftime("%H:%M")
        if day.isoformat() < "2010-06-01":
            continue
        rows.append(
            [
                BLS[name],
                day.isoformat(),
                clock,
                "America/New_York",
                "scheduled",
                "exact",
                page["url"],
                (m[4] + m[5]).strip(),
            ]
        )
write("us_bls.csv", rows)

rows = []
url = (
    "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query"
    "?fields=cusip,security_type,security_term,auction_date,closing_time_comp,announcemt_date"
    "&filter=auction_date:gte:2010-06-01&sort=auction_date&page%5Bsize%5D=10000"
)
cache = BASE / "collected/us/auctions.json"
if not cache.exists():
    cache.write_bytes(
        urllib.request.urlopen(
            urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=120
        ).read()
    )
data = json.loads(cache.read_text())
print("auctions", len(data["data"]), data["meta"].get("total-count"))
groups = collections.defaultdict(list)
for a in data["data"]:
    if not a["closing_time_comp"] or a["closing_time_comp"] == "null":
        continue
    kind = "treasury_bill_auction" if a["security_type"] == "Bill" else "treasury_coupon_auction"
    clock = datetime.strptime(a["closing_time_comp"].strip(), "%I:%M %p").strftime("%H:%M")
    groups[(kind, a["auction_date"], clock)].append(a["security_term"] + " " + a["security_type"])
for (kind, day, clock), terms in groups.items():
    rows.append(
        [
            kind,
            day,
            clock,
            "America/New_York",
            "scheduled",
            "exact",
            "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query",
            "Competitive bidding closes: " + "; ".join(sorted(set(terms))),
        ]
    )
write("treasury_auctions.csv", rows)
