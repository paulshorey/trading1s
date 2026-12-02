-- Immutable OHLCV datasets. Only completed publications are visible to training readers.
CREATE TABLE research.structure_dataset (
    dataset text PRIMARY KEY,
    manifest jsonb NOT NULL,
    complete boolean NOT NULL DEFAULT false
);
CREATE TABLE research.structure_day (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset text NOT NULL REFERENCES research.structure_dataset,
    trade_date date NOT NULL,
    product text NOT NULL,
    symbol text,
    delivery date,
    selection_reason text NOT NULL,
    file_sha256 text NOT NULL,
    rows integer NOT NULL CHECK (rows > 0),
    copy_sha256 text NOT NULL,
    UNIQUE (dataset, trade_date)
);
CREATE TABLE research.structure_second (
    day_id integer NOT NULL REFERENCES research.structure_day,
    end_ns bigint NOT NULL,
    slot_ordinal bigint NOT NULL,
    instrument_id bigint,
    observed boolean NOT NULL,
    coverage_known boolean NOT NULL,
    eligible boolean NOT NULL,
    fast_price_trend smallint,
    fast_rsi_trend smallint,
    fast_agree_rsi_fast smallint,
    fast_agree_rsi_middle smallint,
    fast_agree_rsi_slow smallint,
    fast_close_above_high smallint,
    fast_close_below_low smallint,
    fast_opposing_breach smallint,
    fast_trend_invalidated smallint,
    fast_support_distance_atr double precision,
    fast_rsi_change_points double precision,
    middle_price_trend smallint,
    middle_rsi_trend smallint,
    middle_agree_rsi_fast smallint,
    middle_agree_rsi_middle smallint,
    middle_agree_rsi_slow smallint,
    middle_close_above_high smallint,
    middle_close_below_low smallint,
    middle_opposing_breach smallint,
    middle_trend_invalidated smallint,
    middle_support_distance_atr double precision,
    middle_rsi_change_points double precision,
    slow_price_trend smallint,
    slow_rsi_trend smallint,
    slow_agree_rsi_fast smallint,
    slow_agree_rsi_middle smallint,
    slow_agree_rsi_slow smallint,
    slow_close_above_high smallint,
    slow_close_below_low smallint,
    slow_opposing_breach smallint,
    slow_trend_invalidated smallint,
    slow_support_distance_atr double precision,
    slow_rsi_change_points double precision,
    PRIMARY KEY (day_id, end_ns)
);
CREATE VIEW research.structure_training AS
SELECT d.dataset, d.trade_date, d.product, d.symbol, d.delivery, d.selection_reason, s.*
FROM research.structure_dataset b
JOIN research.structure_day d USING (dataset)
JOIN research.structure_second s ON s.day_id = d.id
WHERE b.complete;
