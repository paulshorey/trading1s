"""Transactional day-level PostgreSQL publication with full binary COPY read-back."""

import hashlib
import struct

import numpy as np
from psycopg.types.json import Jsonb
from strategy_core.decision_structure import COLUMNS, FLOATS
from strategy_core.features import Unit

from . import db
from .structure_archive import open_dataset, read_day

TYPES = dict(
    day_id=">i4",
    end_ns=">i8",
    slot_ordinal=">i8",
    instrument_id=">i8",
    observed="u1",
    coverage_known="u1",
    eligible="u1",
    **{key: ">f8" if key.endswith(FLOATS) else ">i2" for key in COLUMNS},
)
FIELDS = ", ".join(TYPES)


def validate_values(data):
    """Reject values that cannot round-trip through the v1 SQL representation."""
    ends = data["end_ns"]
    if np.any(ends[1:] <= ends[:-1]):
        raise ValueError("Structure end_ns must increase strictly")
    ids = data["instrument_id"]
    if np.any((ids != -1) & ((ids <= 0) | (ids >= 2**32))):
        raise ValueError("Invalid structure instrument_id")
    for field, unit in COLUMNS.items():
        values = data[field]
        if unit in (Unit.FLAG, Unit.RATIO):
            valid = (values == 0) | (values == 1)
            if unit == Unit.RATIO:
                valid |= values == -1
            invalid = ~(valid | np.isnan(values))
        else:
            invalid = np.isinf(values)
        if invalid.any():
            raise ValueError(f"Invalid structure value for {field}")


def binary_rows(day_id, data):
    """PostgreSQL binary COPY: field count, then (length, network-order value) per field."""
    yield b"PGCOPY\n\xff\r\n\0" + bytes(8)
    for start in range(0, len(data["end_ns"]), 4096):
        stop = min(start + 4096, len(data["end_ns"]))
        n = stop - start
        chunks = [np.tile(np.frombuffer(struct.pack(">h", len(TYPES)), "u1"), (n, 1))]
        masks = [np.ones((n, 2), bool)]
        for name, dtype in TYPES.items():
            v = np.full(n, day_id) if name == "day_id" else data[name][start:stop]
            known = v >= 0 if name == "instrument_id" else np.isfinite(v)
            width = np.dtype(dtype).itemsize
            length = np.where(known, width, -1).astype(">i4").view("u1").reshape(n, 4)
            value = np.where(known, v, 0).astype(dtype).view("u1").reshape(n, width)
            chunks.extend((length, value))
            masks.extend((np.ones((n, 4), bool), np.broadcast_to(known[:, None], (n, width))))
        yield np.hstack(chunks)[np.hstack(masks)].tobytes()
    yield b"\xff\xff"


def database_digest(conn, day_id):
    sha = hashlib.sha256()
    query = (
        f"COPY (SELECT {FIELDS} FROM research.structure_second "
        "WHERE day_id=%s ORDER BY end_ns) TO STDOUT (FORMAT BINARY)"
    )
    with conn.cursor().copy(query, (day_id,)) as stream:
        for block in stream:
            sha.update(block)
    return sha.hexdigest()


def store_day(conn, seal, day, metadata, data):
    old = conn.execute(
        "SELECT id,copy_sha256,product,symbol,to_char(delivery,'YYYY-MM-DD'),"
        "selection_reason,file_sha256,rows "
        "FROM research.structure_day WHERE dataset=%s AND trade_date=%s",
        (seal, day),
    ).fetchone()
    sha = hashlib.sha256()
    if old is not None:
        day_id, recorded, *stored_metadata = old
        if tuple(stored_metadata) != metadata:
            return f"Existing structure day metadata differs on {day}"
        for block in binary_rows(day_id, data):
            sha.update(block)
        expected = sha.hexdigest()
        if recorded != expected or database_digest(conn, day_id) != expected:
            return f"Database structure read-back differs on {day}"
        return None

    day_id = conn.execute(
        """INSERT INTO research.structure_day(
           dataset,trade_date,product,symbol,delivery,
           selection_reason,file_sha256,rows,copy_sha256)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'') RETURNING id""",
        (seal, day, *metadata),
    ).fetchone()[0]
    with conn.cursor().copy(
        f"COPY research.structure_second ({FIELDS}) FROM STDIN (FORMAT BINARY)"
    ) as stream:
        for block in binary_rows(day_id, data):
            sha.update(block)
            stream.write(block)
    expected = sha.hexdigest()
    if database_digest(conn, day_id) != expected:
        raise ValueError(f"Database structure read-back differs on {day}")
    conn.execute("UPDATE research.structure_day SET copy_sha256=%s WHERE id=%s", (expected, day_id))
    return None


def hide_dataset(conn, seal):
    conn.execute("UPDATE research.structure_dataset SET complete=false WHERE dataset=%s", (seal,))


def store(conn, path):
    return _store_bundle(conn, path, open_dataset(path))


def _store_bundle(conn, path, bundle):
    seal = path.stem
    with conn.transaction():
        conn.execute(
            "INSERT INTO research.structure_dataset(dataset,manifest) VALUES (%s,%s) "
            "ON CONFLICT DO NOTHING",
            (seal, Jsonb(bundle)),
        )
        stored_manifest, complete = conn.execute(
            "SELECT manifest,complete FROM research.structure_dataset WHERE dataset=%s FOR UPDATE",
            (seal,),
        ).fetchone()
        manifest_matches = stored_manifest == bundle
        if not manifest_matches:
            hide_dataset(conn, seal)
        elif complete:
            registered = {
                day
                for (day,) in conn.execute(
                    "SELECT to_char(trade_date,'YYYY-MM-DD') FROM research.structure_day "
                    "WHERE dataset=%s",
                    (seal,),
                )
            }
            if registered != bundle["days"].keys():
                hide_dataset(conn, seal)
    if not manifest_matches:
        raise ValueError("Database manifest differs")
    total = 0
    for day, entry in sorted(bundle["days"].items()):
        data = read_day(path.parent, entry)
        validate_values(data)
        chosen = entry["selected"] or {}
        metadata = (
            bundle["contract"]["product"],
            chosen.get("symbol"),
            chosen.get("delivery"),
            entry["reason"],
            entry["sha256"],
            entry["rows"],
        )
        with conn.transaction():
            conn.execute(
                "SELECT dataset FROM research.structure_dataset WHERE dataset=%s FOR UPDATE",
                (seal,),
            )
            mismatch = store_day(conn, seal, day, metadata, data)
            if mismatch:
                hide_dataset(conn, seal)
        if mismatch:
            raise ValueError(mismatch)
        total += entry["rows"]
    with conn.transaction():
        days, rows = conn.execute(
            "SELECT count(*),sum(rows) FROM research.structure_day WHERE dataset=%s", (seal,)
        ).fetchone()
        complete = days == len(bundle["days"]) and rows == total
        conn.execute(
            "UPDATE research.structure_dataset SET complete=%s WHERE dataset=%s", (complete, seal)
        )
    if not complete:
        raise ValueError("Incomplete structure registration")
    return dict(dataset=seal, days=days, rows=total)


def load(path):
    bundle = open_dataset(path)
    with db.connect() as conn:
        conn.autocommit = True
        if conn.execute("SELECT current_database()").fetchone()[0] != "trading1s":
            raise ValueError("Structure publication requires the trading1s database")
        pending = [(r["name"], r["state"]) for r in db.status(conn) if r["state"] != "applied"]
        if pending == [("native_structure", "pending")]:
            db.migrate(conn)
        elif pending:
            raise ValueError(
                f"Resolve earlier trading1s migrations before loading structure: {pending}"
            )
        return _store_bundle(conn, path, bundle)
