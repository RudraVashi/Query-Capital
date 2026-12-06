-- =====================================================================
-- QueryCapital — CSCI 3443 Database Systems, Stage 4
-- schema.sql : DDL for the 7 tables, indexes, the holdings-maintenance
--              trigger, and the views used by the drift advisor.
-- Target: PostgreSQL 16.  Re-runnable: drops everything first.
-- =====================================================================
SET client_min_messages = warning;

DROP VIEW  IF EXISTS v_sector_allocation CASCADE;
DROP VIEW  IF EXISTS v_holding_values    CASCADE;
DROP TABLE IF EXISTS target_allocations  CASCADE;
DROP TABLE IF EXISTS watchlist           CASCADE;
DROP TABLE IF EXISTS transactions        CASCADE;
DROP TABLE IF EXISTS holdings            CASCADE;
DROP TABLE IF EXISTS assets              CASCADE;
DROP TABLE IF EXISTS portfolios          CASCADE;
DROP TABLE IF EXISTS users               CASCADE;
DROP FUNCTION IF EXISTS recompute_holding(INT, INT) CASCADE;
DROP FUNCTION IF EXISTS trg_transactions_sync()     CASCADE;

-- ---------------------------------------------------------------------
-- 1. Users
-- ---------------------------------------------------------------------
CREATE TABLE users (
    user_id        SERIAL PRIMARY KEY,
    username       VARCHAR(50)  NOT NULL UNIQUE,
    email          VARCHAR(100) NOT NULL UNIQUE,
    password_hash  VARCHAR(255) NOT NULL,
    created_at     TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_email_format CHECK (email LIKE '%_@_%._%')
);

-- ---------------------------------------------------------------------
-- 2. Portfolios   (Users 1 ── N Portfolios)
-- ---------------------------------------------------------------------
CREATE TABLE portfolios (
    portfolio_id    SERIAL PRIMARY KEY,
    user_id         INT          NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    portfolio_name  VARCHAR(100) NOT NULL,
    account_type    VARCHAR(50)  NOT NULL,
    created_at      TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_account_type CHECK (account_type IN ('brokerage', 'retirement', 'crypto')),
    CONSTRAINT uq_portfolio_name_per_user UNIQUE (user_id, portfolio_name)
);

-- ---------------------------------------------------------------------
-- 3. Assets
-- ---------------------------------------------------------------------
CREATE TABLE assets (
    asset_id       SERIAL PRIMARY KEY,
    ticker         VARCHAR(10)   NOT NULL UNIQUE,
    asset_name     VARCHAR(100)  NOT NULL,
    sector         VARCHAR(50)   NOT NULL,
    asset_type     VARCHAR(30)   NOT NULL,
    current_price  DECIMAL(10,2) DEFAULT 0.00,
    CONSTRAINT chk_asset_type CHECK (asset_type IN ('stock', 'ETF', 'crypto', 'bond')),
    CONSTRAINT chk_price_nonneg CHECK (current_price >= 0)
);

-- ---------------------------------------------------------------------
-- 4. Holdings   (Portfolios 1 ── N Holdings, Assets 1 ── N Holdings)
--    One row per (portfolio, asset); maintained from the transaction
--    ledger by the trigger defined below.
-- ---------------------------------------------------------------------
CREATE TABLE holdings (
    holding_id      SERIAL PRIMARY KEY,
    portfolio_id    INT           NOT NULL REFERENCES portfolios(portfolio_id) ON DELETE CASCADE,
    asset_id        INT           NOT NULL REFERENCES assets(asset_id)         ON DELETE RESTRICT,
    quantity        DECIMAL(12,4) NOT NULL,
    avg_cost_basis  DECIMAL(10,2) NOT NULL,
    CONSTRAINT chk_holding_qty  CHECK (quantity > 0),
    CONSTRAINT chk_holding_cost CHECK (avg_cost_basis >= 0),
    CONSTRAINT uq_holding UNIQUE (portfolio_id, asset_id)
);

-- ---------------------------------------------------------------------
-- 5. Transactions   (Portfolios 1 ── N Transactions, Assets 1 ── N Transactions)
--    For a dividend row: quantity = shares that were paid,
--                        price_per_unit = dividend per share.
-- ---------------------------------------------------------------------
CREATE TABLE transactions (
    transaction_id    SERIAL PRIMARY KEY,
    portfolio_id      INT           NOT NULL REFERENCES portfolios(portfolio_id) ON DELETE CASCADE,
    asset_id          INT           NOT NULL REFERENCES assets(asset_id)         ON DELETE RESTRICT,
    transaction_type  VARCHAR(10)   NOT NULL,
    quantity          DECIMAL(12,4) NOT NULL,
    price_per_unit    DECIMAL(10,2) NOT NULL,
    transaction_date  DATE          NOT NULL,
    CONSTRAINT chk_txn_type  CHECK (transaction_type IN ('buy', 'sell', 'dividend')),
    CONSTRAINT chk_txn_qty   CHECK (quantity > 0),
    CONSTRAINT chk_txn_price CHECK (price_per_unit >= 0)
);

-- ---------------------------------------------------------------------
-- 6. Watchlist   (Users 1 ── N Watchlist, Assets 1 ── N Watchlist)
-- ---------------------------------------------------------------------
CREATE TABLE watchlist (
    watchlist_id  SERIAL PRIMARY KEY,
    user_id       INT NOT NULL REFERENCES users(user_id)   ON DELETE CASCADE,
    asset_id      INT NOT NULL REFERENCES assets(asset_id) ON DELETE CASCADE,
    added_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_watch UNIQUE (user_id, asset_id)
);

-- ---------------------------------------------------------------------
-- 7. TargetAllocations   (Portfolios 1 ── N TargetAllocations)
-- ---------------------------------------------------------------------
CREATE TABLE target_allocations (
    allocation_id      SERIAL PRIMARY KEY,
    portfolio_id       INT          NOT NULL REFERENCES portfolios(portfolio_id) ON DELETE CASCADE,
    sector             VARCHAR(50)  NOT NULL,
    target_percentage  DECIMAL(5,2) NOT NULL,
    drift_threshold    DECIMAL(5,2) DEFAULT 5.00,
    CONSTRAINT chk_target_pct CHECK (target_percentage BETWEEN 0 AND 100),
    CONSTRAINT chk_threshold  CHECK (drift_threshold > 0 AND drift_threshold <= 100),
    CONSTRAINT uq_target_sector UNIQUE (portfolio_id, sector)
);

-- ---------------------------------------------------------------------
-- Indexes on foreign keys / common filter columns
-- (UNIQUE constraints above already create indexes on
--  (portfolio_id, asset_id), (user_id, asset_id), (portfolio_id, sector)).
-- ---------------------------------------------------------------------
CREATE INDEX idx_portfolios_user      ON portfolios(user_id);
CREATE INDEX idx_holdings_asset       ON holdings(asset_id);
CREATE INDEX idx_txn_portfolio_asset  ON transactions(portfolio_id, asset_id, transaction_date);
CREATE INDEX idx_txn_date             ON transactions(transaction_date);
CREATE INDEX idx_txn_asset            ON transactions(asset_id);
CREATE INDEX idx_watchlist_asset      ON watchlist(asset_id);
CREATE INDEX idx_assets_sector        ON assets(sector);
CREATE INDEX idx_assets_type          ON assets(asset_type);

-- =====================================================================
-- Holdings maintenance: the transaction table is the source of truth.
-- After any INSERT / UPDATE / DELETE on transactions, the affected
-- (portfolio, asset) holding is rebuilt by replaying its ledger in date
-- order using a weighted-average cost basis.  Overselling (or recording
-- a dividend on a position not held) raises an error, which rolls the
-- whole statement back.
-- =====================================================================
CREATE OR REPLACE FUNCTION recompute_holding(p_portfolio INT, p_asset INT)
RETURNS VOID AS $$
DECLARE
    r        RECORD;
    v_qty    NUMERIC := 0;
    v_avg    NUMERIC := 0;
    v_ticker TEXT;
BEGIN
    -- Portfolio is being deleted (ON DELETE CASCADE) – nothing to rebuild.
    IF NOT EXISTS (SELECT 1 FROM portfolios WHERE portfolio_id = p_portfolio) THEN
        RETURN;
    END IF;

    FOR r IN
        SELECT transaction_type, quantity, price_per_unit, transaction_date
        FROM transactions
        WHERE portfolio_id = p_portfolio AND asset_id = p_asset
        ORDER BY transaction_date, transaction_id
    LOOP
        IF r.transaction_type = 'buy' THEN
            v_avg := (v_qty * v_avg + r.quantity * r.price_per_unit) / (v_qty + r.quantity);
            v_qty := v_qty + r.quantity;
        ELSIF r.transaction_type = 'sell' THEN
            IF r.quantity > v_qty + 0.00001 THEN
                SELECT ticker INTO v_ticker FROM assets WHERE asset_id = p_asset;
                RAISE EXCEPTION 'Cannot sell % % on %: only % held at that date',
                    r.quantity, v_ticker, r.transaction_date, round(v_qty, 4)
                    USING ERRCODE = 'check_violation';
            END IF;
            v_qty := v_qty - r.quantity;
            IF v_qty < 0.00001 THEN v_qty := 0; v_avg := 0; END IF;
        ELSIF r.transaction_type = 'dividend' THEN
            IF v_qty <= 0 THEN
                SELECT ticker INTO v_ticker FROM assets WHERE asset_id = p_asset;
                RAISE EXCEPTION 'Cannot record a % dividend on %: position not held at that date',
                    v_ticker, r.transaction_date
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
    END LOOP;

    IF v_qty > 0 THEN
        INSERT INTO holdings (portfolio_id, asset_id, quantity, avg_cost_basis)
        VALUES (p_portfolio, p_asset, round(v_qty, 4), round(v_avg, 2))
        ON CONFLICT (portfolio_id, asset_id)
        DO UPDATE SET quantity = EXCLUDED.quantity, avg_cost_basis = EXCLUDED.avg_cost_basis;
    ELSE
        DELETE FROM holdings WHERE portfolio_id = p_portfolio AND asset_id = p_asset;
    END IF;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION trg_transactions_sync()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        PERFORM recompute_holding(OLD.portfolio_id, OLD.asset_id);
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        PERFORM recompute_holding(NEW.portfolio_id, NEW.asset_id);
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER transactions_sync_holdings
AFTER INSERT OR UPDATE OR DELETE ON transactions
FOR EACH ROW EXECUTE FUNCTION trg_transactions_sync();

-- =====================================================================
-- Views
-- =====================================================================

-- Every holding valued at the current price (Holdings ⋈ Assets).
CREATE VIEW v_holding_values AS
SELECT h.holding_id,
       h.portfolio_id,
       h.asset_id,
       a.ticker,
       a.asset_name,
       a.sector,
       a.asset_type,
       h.quantity,
       h.avg_cost_basis,
       a.current_price,
       ROUND(h.quantity * h.avg_cost_basis, 2)                     AS cost_value,
       ROUND(h.quantity * a.current_price, 2)                      AS market_value,
       ROUND(h.quantity * (a.current_price - h.avg_cost_basis), 2) AS unrealized_gain,
       CASE WHEN h.avg_cost_basis > 0
            THEN ROUND(100 * (a.current_price - h.avg_cost_basis) / h.avg_cost_basis, 2)
       END                                                         AS gain_pct
FROM holdings h
JOIN assets a ON a.asset_id = h.asset_id;

-- Actual vs. target allocation per (portfolio, sector).
-- FULL OUTER JOIN keeps sectors that are held but have no target
-- (target = 0 → everything held there is "excess") and sectors that
-- have a target but no holdings (actual = 0 → underweight).
CREATE VIEW v_sector_allocation AS
WITH actual AS (
    SELECT portfolio_id, sector, SUM(market_value) AS actual_value
    FROM v_holding_values
    GROUP BY portfolio_id, sector
),
combined AS (
    SELECT COALESCE(ac.portfolio_id, t.portfolio_id) AS portfolio_id,
           COALESCE(ac.sector, t.sector)             AS sector,
           COALESCE(ac.actual_value, 0)              AS actual_value,
           COALESCE(t.target_percentage, 0)          AS target_pct,
           COALESCE(t.drift_threshold, 5.00)         AS threshold,
           (t.allocation_id IS NOT NULL)             AS has_target
    FROM actual ac
    FULL OUTER JOIN target_allocations t
           ON t.portfolio_id = ac.portfolio_id AND t.sector = ac.sector
),
with_total AS (
    SELECT c.*,
           SUM(c.actual_value) OVER (PARTITION BY c.portfolio_id) AS total_value
    FROM combined c
),
with_pct AS (
    SELECT w.*,
           COALESCE(100 * w.actual_value / NULLIF(w.total_value, 0), 0) AS raw_actual_pct
    FROM with_total w
)
SELECT portfolio_id,
       sector,
       has_target,
       actual_value,
       total_value,
       ROUND(raw_actual_pct, 2)                               AS actual_pct,
       target_pct,
       threshold,
       ROUND(raw_actual_pct - target_pct, 2)                  AS drift_pct,
       ROUND(total_value * target_pct / 100, 2)               AS target_value,
       ROUND(total_value * target_pct / 100 - actual_value, 2) AS rebalance_amount,
       CASE
           WHEN ABS(raw_actual_pct - target_pct) > threshold THEN
               CASE WHEN raw_actual_pct > target_pct THEN 'OVERWEIGHT' ELSE 'UNDERWEIGHT' END
           ELSE 'ON TARGET'
       END                                                    AS status
FROM with_pct;
