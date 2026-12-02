"""Auditable offline front selection for the bounded 2021 GC benchmark."""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

from .databento_common import instrument_id

# Clearing advisories are retrospective cross-checks. Decisions use the stricter
# fixed seven-calendar-day pre-delivery exclusion, available at the prior close.
# delivery month, first intent, first notice, last trade, CME advisory (year/URL stem).
DELIVERIES = {
    "2021-02-01": ("2021-01-28", "2021-01-29", "2021-02-24", "2021/01/Chadv21-031"),
    "2021-04-01": ("2021-03-30", "2021-03-31", "2021-04-28", "2021/03/Chadv21-092"),
    "2021-06-01": ("2021-05-27", "2021-05-28", "2021-06-28", "2021/05/Chadv21-180R"),
    "2021-08-01": ("2021-07-29", "2021-07-30", "2021-08-27", "2021/07/Chadv21-260"),
    "2021-10-01": ("2021-09-29", "2021-09-30", "2021-10-27", "2021/09/Chadv21-329"),
    "2021-12-01": ("2021-11-29", "2021-11-30", "2021-12-29", "2021/11/Chadv21-426"),
    "2022-02-01": ("2022-01-28", "2022-01-31", "2022-02-24", "2022/01/Chadv22-020"),
}


def front_table(
    sessions, partitions, mappings, *, edition=None, incumbent=None, previous_mappings=None
):
    by_day = defaultdict(list)
    for part in partitions:
        by_day[part["trade_date"]].append(part)
    rows = []
    previous = None
    for day, session in sorted(sessions.items()):
        start = session["intervals"][0][0]
        opening_day = datetime.fromtimestamp(start // 1_000_000_000, UTC).date()
        candidates = []
        eligible = []
        incomplete_candidate = False
        for part in by_day.get(previous, ()):
            # A later first print on the same UTC date can create a retrospective
            # empty partition. This delivery was not yet evidenced at the prior close.
            if (
                not part["volume"]
                and part.get("unproven_before_ns", 0) >= sessions[previous]["intervals"][-1][1]
            ):
                continue
            delivery = part["delivery_month"]
            symbol = part["symbol"]
            iid = instrument_id(mappings, symbol, opening_day)
            ref = edition["deliveries"].get(symbol) if edition else None
            if edition and (ref is None or ref["delivery_month"] != delivery):
                reason = "outside_verified_delivery_set"
            elif edition and not ref["listed"] <= previous < day < ref["exclude_from"]:
                reason = "outside_eligible_dates"
            elif not edition and delivery not in DELIVERIES:
                reason = "outside_verified_delivery_set"
            elif not edition and day >= str(date.fromisoformat(delivery) - timedelta(days=7)):
                reason = "delivery_buffer"
            elif edition and incumbent and delivery < incumbent:
                reason = "backward_roll"
            elif edition and iid is None:
                reason = "unmapped_at_open"
            elif edition and any(
                instrument_id(
                    previous_mappings if previous_mappings is not None else mappings,
                    symbol,
                    date.fromisoformat(utc),
                )
                is None
                for utc in sessions[previous]["utc_conditions"]
            ):
                reason = "unmapped_prior_session"
                incomplete_candidate = True
            # Listing-time uncertainty masks dense price windows. A complete
            # native source scan still observed every prior-session volume print.
            elif part["volume"] <= 0:
                reason = "no_prior_observations"
            elif incumbent and delivery < incumbent:
                reason = "backward_roll"
            elif iid is None:
                reason = "unmapped_at_open"
            else:
                reason = "eligible"
                eligible.append((-part["volume"], delivery != incumbent, delivery, symbol, iid))
            candidates.append(
                dict(
                    symbol=symbol,
                    delivery=delivery,
                    prior_volume=part["volume"],
                    opening_instrument_id=iid,
                    reason=reason,
                )
            )
        selection = None
        if previous is None:
            reason = "no_prior_session"
        elif "provisional_holiday_segment" in (
            session.get("date_status"),
            sessions[previous].get("date_status"),
        ):
            reason = "unverified_trade_date"
        elif sessions[previous].get("unknown_intervals") or set(
            sessions[previous]["utc_conditions"].values()
        ) != {"available"}:
            reason = "incomplete_prior_coverage"
        elif incomplete_candidate:
            reason = "incomplete_prior_mapping"
        elif not eligible:
            reason = "no_eligible_prior_volume"
        else:
            _, _, delivery, symbol, iid = min(eligible)
            reason = "retain" if delivery == incumbent else "roll" if incumbent else "initialize"
            incumbent = delivery
            selection = dict(symbol=symbol, delivery=delivery, instrument_id=iid)
        rows.append(
            dict(
                trade_date=day,
                open_ns=start,
                source_trade_date=previous,
                selected=selection,
                reason=reason,
                candidates=candidates,
            )
        )
        previous = day
    if edition:
        return dict(
            product=edition["product"], delivery_evidence=edition["deliveries"], sessions=rows
        )
    return dict(
        product="GC",
        year=2021,
        delivery_buffer_days=7,
        delivery_evidence={
            month: dict(
                first_intent=v[0],
                first_notice=v[1],
                last_trade=v[2],
                source=f"https://www.cmegroup.com/notices/clearing/{v[3]}.pdf",
            )
            for month, v in DELIVERIES.items()
        },
        sessions=rows,
    )
