-- Reference calendar editions resolved from lib/strategy-core's reference files.
-- Local wall times keep their IANA zone; the UTC instants are derived with pinned tzdata.
CREATE TABLE market.calendar_edition (
    edition text PRIMARY KEY,
    loaded_at timestamptz NOT NULL DEFAULT now(),
    tzdata_version text NOT NULL,
    library_version text NOT NULL,
    first_date date NOT NULL,
    last_date date NOT NULL CHECK (last_date >= first_date)
);

CREATE TABLE market.calendar_source (
    edition text NOT NULL REFERENCES market.calendar_edition ON DELETE CASCADE,
    source text NOT NULL,
    url text NOT NULL,
    archive_url text NOT NULL,
    retrieved date,
    sha256 text NOT NULL,
    note text NOT NULL,
    PRIMARY KEY (edition, source)
);

CREATE TABLE market.calendar_product (
    edition text NOT NULL REFERENCES market.calendar_edition ON DELETE CASCADE,
    product text NOT NULL,
    name text NOT NULL,
    exchange text NOT NULL,
    session_group text NOT NULL,
    sessions_from date NOT NULL,
    settlement text NOT NULL,
    PRIMARY KEY (edition, product)
);

CREATE TABLE market.calendar_product_term (
    edition text NOT NULL,
    product text NOT NULL,
    valid_from date NOT NULL,
    valid_through date NOT NULL CHECK (valid_through >= valid_from),
    tick_size numeric NOT NULL CHECK (tick_size > 0),
    multiplier numeric NOT NULL CHECK (multiplier > 0),
    currency text NOT NULL,
    source text NOT NULL,
    PRIMARY KEY (edition, product, valid_from),
    FOREIGN KEY (edition, product) REFERENCES market.calendar_product ON DELETE CASCADE
);

-- One row per continuous scheduled-open interval. A trade date can hold several.
CREATE TABLE market.calendar_session (
    edition text NOT NULL,
    product text NOT NULL,
    trade_date date NOT NULL,
    segment smallint NOT NULL,
    opens_at timestamptz NOT NULL,
    closes_at timestamptz NOT NULL CHECK (closes_at > opens_at),
    zone text NOT NULL,
    open_local timestamp NOT NULL,
    close_local timestamp NOT NULL,
    kind text NOT NULL,
    evidence text NOT NULL,
    source text NOT NULL,
    PRIMARY KEY (edition, product, opens_at),
    FOREIGN KEY (edition, product) REFERENCES market.calendar_product ON DELETE CASCADE
);
CREATE INDEX calendar_session_trade_date ON market.calendar_session (edition, product, trade_date);

CREATE TABLE market.calendar_event (
    edition text NOT NULL REFERENCES market.calendar_edition ON DELETE CASCADE,
    event text NOT NULL,
    category text NOT NULL,
    venue text NOT NULL,
    zone text NOT NULL,
    scope text[] NOT NULL,
    scheduled boolean NOT NULL,
    covered_from date NOT NULL,
    covered_through date NOT NULL,
    description text NOT NULL,
    PRIMARY KEY (edition, event)
);

-- `status` is scheduled or unscheduled. Only scheduled rows may feed a countdown.
CREATE TABLE market.calendar_occurrence (
    edition text NOT NULL,
    event text NOT NULL,
    occurs_at timestamptz NOT NULL,
    zone text NOT NULL,
    local_at timestamp NOT NULL,
    status text NOT NULL CHECK (status IN ('scheduled', 'unscheduled')),
    time_precision text NOT NULL CHECK (time_precision IN ('exact', 'approx')),
    source text NOT NULL,
    PRIMARY KEY (edition, event, occurs_at),
    FOREIGN KEY (edition, event) REFERENCES market.calendar_event ON DELETE CASCADE
);
CREATE INDEX calendar_occurrence_time ON market.calendar_occurrence (edition, occurs_at);

CREATE TABLE market.calendar_contract (
    edition text NOT NULL,
    product text NOT NULL,
    delivery_month date NOT NULL,
    symbol text NOT NULL,
    first_observed date,
    last_observed date,
    last_trade_at timestamptz NOT NULL,
    last_trade_local timestamp NOT NULL,
    zone text NOT NULL,
    first_notice date,
    basis text NOT NULL,
    source text NOT NULL,
    note text NOT NULL,
    PRIMARY KEY (edition, product, delivery_month),
    FOREIGN KEY (edition, product) REFERENCES market.calendar_product ON DELETE CASCADE
);
