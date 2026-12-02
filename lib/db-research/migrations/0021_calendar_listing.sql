-- Documentary listing evidence. Older editions can have no rows.
CREATE TABLE market.calendar_listing (
    edition text NOT NULL,
    product text NOT NULL,
    delivery_month date NOT NULL,
    listed date NOT NULL,
    source text NOT NULL,
    PRIMARY KEY (edition, product, delivery_month),
    FOREIGN KEY (edition, product, delivery_month)
        REFERENCES market.calendar_contract ON DELETE CASCADE,
    FOREIGN KEY (edition, source) REFERENCES market.calendar_source
);
