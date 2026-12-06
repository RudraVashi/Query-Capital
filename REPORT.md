# QueryCapital: An Investment Portfolio Management and Drift-Aware Rebalancing System

**CSCI 3443 Database Systems, Fall 2026, Trinity University. Final Project Report (Stage 4)**

**Group:** QueryCapital
**Members:** Rudra, Garrett, Ahmet
**Source code, data and setup instructions:** https://github.com/RudraVashi/Query-Capital

---

## 1. Introduction

### 1.1 What the application is
QueryCapital is a database-driven web application for individual investors. A user can:

- open several **portfolios** (taxable brokerage, retirement, crypto);
- record every **transaction** (buy, sell, dividend);
- see derived **holdings** with cost basis, market value and unrealized gain;
- browse and search a universe of 95 real **assets** (stocks, ETFs, bond funds, cryptocurrencies);
- keep a **watchlist** of ideas;
- declare a **target allocation** per sector for each portfolio.

The centerpiece is the **Portfolio Drift Detection & Rebalancing Advisor**. It measures how far each portfolio has drifted from its targets and recommends a concrete, share-level, tax-aware set of trades to fix the drift. The trades can be executed atomically with one click.

### 1.2 Motivation
Most investors decide on an allocation once ("40 % tech, 10 % healthcare …") and then let markets move it. A strong year for technology silently turns a moderate portfolio into an aggressive one. Rebalancing is the standard fix, but doing it by hand is tedious:

1. aggregate positions across many holdings;
2. compute weights by sector;
3. compare them with targets;
4. decide which positions to sell (preferably the ones that trigger the least tax);
5. decide what to buy;
6. round to whole shares.

That workflow is a natural fit for a relational database. The data is highly relational (users → portfolios → holdings/transactions ← assets), and the analysis is joins, grouping, aggregation and window functions. We chose this domain over others because it requires non-trivial SQL, has an obvious real-world user, and lets us build an advanced function that existing free tools do not offer.

### 1.3 Similar applications and how we differ
| Application | What it does | What it lacks that QueryCapital provides |
|---|---|---|
| Empower (Personal Capital) | Aggregates accounts, shows allocation vs. a model | Shows drift only by asset class; no share-level trades or tax ordering |
| M1 Finance "pies" | Auto-rebalances into its own pies | Works only inside its brokerage; not tax-lot aware for outside holdings; no watchlist input |
| Yahoo Finance / Google Finance portfolios | Track positions and gains | No target allocations or drift detection |
| Spreadsheets | Fully flexible | Manual, error-prone, no integrity constraints |

QueryCapital combines three things in one advisor: **per-sector drift bands**, **tax-aware sell ordering** (losses first, then smallest gains), and **watchlist-aware buy selection**. It also offers three rebalancing strategies: full rebalance, out-of-band only, and invest new cash without selling.

### 1.4 Key components
1. A PostgreSQL schema of 7 tables with full integrity constraints.
2. A PL/pgSQL **trigger** that keeps holdings consistent with the transaction ledger.
3. Two **views** that encode valuation and drift logic.
4. A Flask web application with CRUD pages for every entity, built on raw parameterized SQL.
5. The Drift Advisor (advanced function).
6. A live **SQL Showcase** page of analytical queries.

---

## 2. Database Design

### 2.1 Entity–Relationship model
Entities and relationships (crow's-foot cardinalities):

```
USERS ||──o{ PORTFOLIOS ||──o{ HOLDINGS }o──|| ASSETS
  │               ├──────o{ TRANSACTIONS }o────┘ │
  │               └──────o{ TARGET_ALLOCATIONS   │
  └──────────────────────o{ WATCHLIST }o─────────┘
```

- A **User** owns zero or more **Portfolios** (1:N) and has zero or more **Watchlist** entries (1:N).
- A **Portfolio** has many **Holdings**, many **Transactions** and many **TargetAllocations** (each 1:N).
- An **Asset** appears in many Holdings, Transactions and Watchlist entries (each 1:N).
- Holdings and Watchlist are effectively **associative entities** that resolve the M:N relationships Portfolio–Asset and User–Asset. Each has a UNIQUE pair key.

```mermaid
erDiagram
    USERS ||--o{ PORTFOLIOS : owns
    USERS ||--o{ WATCHLIST : keeps
    PORTFOLIOS ||--o{ HOLDINGS : contains
    PORTFOLIOS ||--o{ TRANSACTIONS : records
    PORTFOLIOS ||--o{ TARGET_ALLOCATIONS : "aims for"
    ASSETS ||--o{ HOLDINGS : "held as"
    ASSETS ||--o{ TRANSACTIONS : "traded in"
    ASSETS ||--o{ WATCHLIST : "watched in"

    USERS {
        int user_id PK
        varchar username UK
        varchar email UK
        varchar password_hash
        timestamp created_at
    }
    PORTFOLIOS {
        int portfolio_id PK
        int user_id FK
        varchar portfolio_name
        varchar account_type
        timestamp created_at
    }
    ASSETS {
        int asset_id PK
        varchar ticker UK
        varchar asset_name
        varchar sector
        varchar asset_type
        decimal current_price
    }
    HOLDINGS {
        int holding_id PK
        int portfolio_id FK
        int asset_id FK
        decimal quantity
        decimal avg_cost_basis
    }
    TRANSACTIONS {
        int transaction_id PK
        int portfolio_id FK
        int asset_id FK
        varchar transaction_type
        decimal quantity
        decimal price_per_unit
        date transaction_date
    }
    WATCHLIST {
        int watchlist_id PK
        int user_id FK
        int asset_id FK
        timestamp added_at
    }
    TARGET_ALLOCATIONS {
        int allocation_id PK
        int portfolio_id FK
        varchar sector
        decimal target_percentage
        decimal drift_threshold
    }
```
*Figure 1. ER diagram (GitHub renders this Mermaid block as a diagram).*

### 2.2 Relational schema
Primary keys are **bold**, foreign keys are *italic*.

- **users**(**user_id**, username, email, password_hash, created_at)
- **portfolios**(**portfolio_id**, *user_id*, portfolio_name, account_type, created_at)
- **assets**(**asset_id**, ticker, asset_name, sector, asset_type, current_price)
- **holdings**(**holding_id**, *portfolio_id*, *asset_id*, quantity, avg_cost_basis)
- **transactions**(**transaction_id**, *portfolio_id*, *asset_id*, transaction_type, quantity, price_per_unit, transaction_date)
- **watchlist**(**watchlist_id**, *user_id*, *asset_id*, added_at)
- **target_allocations**(**allocation_id**, *portfolio_id*, sector, target_percentage, drift_threshold)

### 2.3 Keys and functional dependencies
| Relation | Candidate keys | Non-trivial FDs |
|---|---|---|
| users | {user_id}, {username}, {email} | user_id → username, email, password_hash, created_at; username → user_id; email → user_id |
| portfolios | {portfolio_id}, {user_id, portfolio_name} | portfolio_id → user_id, portfolio_name, account_type, created_at |
| assets | {asset_id}, {ticker} | asset_id → ticker, asset_name, sector, asset_type, current_price; ticker → asset_id |
| holdings | {holding_id}, {portfolio_id, asset_id} | (portfolio_id, asset_id) → holding_id, quantity, avg_cost_basis |
| transactions | {transaction_id} | transaction_id → all attributes |
| watchlist | {watchlist_id}, {user_id, asset_id} | (user_id, asset_id) → watchlist_id, added_at |
| target_allocations | {allocation_id}, {portfolio_id, sector} | (portfolio_id, sector) → allocation_id, target_percentage, drift_threshold |

In every relation, the left side of each FD is a candidate key, so the schema is in **BCNF**.

`sector` is stored as an attribute of `assets` rather than as its own table. It has no attributes of its own, and keeping it denormalized simplifies the drift GROUP BY. A `sectors` lookup table is a natural future extension (§4.3).

`holdings` is **derived data**: it can be recomputed from `transactions`. We store it anyway (controlled redundancy) because nearly every page reads current positions. The trigger in §2.5 guarantees that it stays consistent.

### 2.4 Integrity constraints
- **CHECK:**
  - `account_type ∈ {brokerage, retirement, crypto}`
  - `asset_type ∈ {stock, ETF, crypto, bond}`
  - `transaction_type ∈ {buy, sell, dividend}`
  - quantities > 0, prices ≥ 0
  - `0 ≤ target_percentage ≤ 100`, `drift_threshold > 0`
  - a basic e-mail pattern
- **UNIQUE:** username, email, ticker, (user_id, portfolio_name), (portfolio_id, asset_id) in holdings, (user_id, asset_id) in watchlist, (portfolio_id, sector) in targets.
- **Referential actions:**
  - Deleting a user cascades to portfolios and the watchlist.
  - Deleting a portfolio cascades to holdings, transactions and targets.
  - Deleting an asset is **RESTRICTed** while it is held or traded, because financial history must not disappear silently.
- **Business rule enforced transactionally:** a portfolio's targets must sum to 100 %. The allocation editor performs its UPDATE, INSERT and DELETE statements and then a `SELECT SUM(...)` check inside the same transaction, and rolls everything back if the check fails.

### 2.5 Trigger: the ledger as the source of truth
`recompute_holding(portfolio_id, asset_id)` is a PL/pgSQL function. It replays the transactions of one position in date order:

- **buy:** `avg ← (qty·avg + q·p)/(qty+q)` and `qty ← qty + q`
- **sell:** `qty ← qty − q`, raising an exception if `q > qty` at that date
- **dividend:** raises an exception if the position was not held at that date

It then upserts (`INSERT … ON CONFLICT DO UPDATE`) or deletes the holdings row. An `AFTER INSERT OR UPDATE OR DELETE … FOR EACH ROW` trigger on `transactions` calls it for the old and/or new (portfolio, asset).

Consequences:
1. Holdings can never disagree with the ledger.
2. Editing or deleting any historical transaction automatically fixes the cost basis.
3. Impossible histories are rejected by the database itself, whichever client wrote them. One example is deleting a buy that later sells depend on.

### 2.6 Views
- `v_holding_values`: Holdings ⋈ Assets with `cost_value`, `market_value`, `unrealized_gain` and `gain_pct`.
- `v_sector_allocation`: the core of drift detection.
  1. Aggregates `market_value` by (portfolio, sector).
  2. Combines the result with `target_allocations` through a **FULL OUTER JOIN**. Held sectors without a target become 0 % targets; targeted sectors with no holdings become 0 % actual.
  3. Computes the portfolio total with `SUM(actual_value) OVER (PARTITION BY portfolio_id)`.
  4. Derives `actual_pct`, `drift_pct`, `target_value` and `rebalance_amount`, plus a `CASE` status: OVERWEIGHT / UNDERWEIGHT / ON TARGET relative to each sector's own threshold.

### 2.7 Indexes
In addition to the indexes PostgreSQL creates for primary keys and UNIQUE constraints, we index:

- every foreign key: `portfolios(user_id)`, `holdings(asset_id)`, `transactions(asset_id)`, `watchlist(asset_id)`;
- `transactions(portfolio_id, asset_id, transaction_date)`, which matches exactly the access pattern of the trigger's ledger replay;
- `transactions(transaction_date)`, for date-range filters;
- `assets(sector)` and `assets(asset_type)`, for search filters and the candidate query.

---

## 3. Implementation Details

### 3.1 Platform and languages
| Layer | Choice | Why |
|---|---|---|
| DBMS | PostgreSQL 16 | Window functions, FILTER, FULL OUTER JOIN, PL/pgSQL triggers, rich CHECK constraints |
| Backend | Python 3.12 + Flask 3 | Small and explicit; easy to show the SQL behind each route |
| DB driver | psycopg2, **no ORM** | The course emphasizes SQL; every statement is hand-written and parameterized |
| Templates | Jinja2 | Server-side rendering; no front-end build step |
| UI | Bootstrap 5 + Bootstrap Icons (vendored) | Responsive tables and forms; works offline during the demo |

### 3.2 Data
- **Assets:** 95 real tickers in 13 equity/bond sectors plus 4 crypto sub-sectors, with real names and an approximate static price snapshot.
- **Generator:** `seed.py` produces a deterministic but realistic history for 8 users and 19 portfolios:
  - lump-sum initial purchases that follow each portfolio's strategy (tech growth, dividend income, core-satellite, balanced or aggressive retirement, crypto);
  - dollar-cost averaging every four months;
  - opportunistic buys;
  - partial and full sells;
  - semi-annual dividends for high-yield positions.
- **Historical prices** are back-calculated from the snapshot with a per-sector growth rate plus noise.

The result is 517 transactions, from which the trigger builds 172 holdings, plus 101 target rows and 60 watchlist entries. Because historical prices grow at different rates per sector, portfolios drift from their targets *naturally*, the same way real portfolios do. That gives the advisor realistic input.

### 3.3 Application logic and DB interaction
Each request opens a psycopg2 connection (stored in Flask's `g`) with a `RealDictCursor`. Two helpers wrap all access:

- `query(sql, params)` for reads;
- a `tx()` context manager for writes, which commits on success and rolls back on any exception.

Every value goes through psycopg2 parameter binding (`%s` or `%(name)s`). Dynamic `ORDER BY` clauses are chosen from server-side whitelists, never from raw user input. Database errors (unique, check, foreign key, and the trigger's custom exceptions) are translated into readable flash messages, so the demo shows the database enforcing its own rules.

Page → SQL highlights:
- **Dashboard:** per-portfolio aggregates over `v_holding_values` with a correlated subquery counting flagged sectors; a sector-exposure query using `SUM(SUM(x)) OVER ()`.
- **Portfolio detail:** the required **multi-table join** Portfolios ⋈ Holdings ⋈ Assets, with computed gain/loss and a window-function weight column.
- **Transactions:** WHERE clauses built from optional filters (portfolio, type, date range, ticker prefix with ILIKE).
- **Assets:** search on ticker prefix or name substring, plus sector and type filters, sorting, a correlated `COUNT(DISTINCT user_id)` of holders, and an `EXISTS` watch flag.
- **SQL Showcase:** seven analytical queries run live:
  - a 4-table join;
  - a CTE leaderboard with FILTER and RANK;
  - dividend income by year with a running total;
  - platform sector exposure;
  - the most-watched assets with a correlated EXISTS;
  - an anti-join for assets nobody holds or watches;
  - portfolios ranked by drift score.

### 3.4 Advanced function: the Drift Detection & Rebalancing Advisor
**Step 1: Detection (SQL).** `SELECT … FROM v_sector_allocation WHERE portfolio_id = %s` returns, for each sector:

- actual and target values and percentages;
- drift in percentage points;
- the threshold;
- the status;
- the dollar amount needed to reach the target.

The page summarizes the portfolio with a **drift score** = Σ|drift| / 2, the percentage of the portfolio that must change hands to be exactly on target.

**Step 2: Sector dollar plan.** The user picks one of three strategies:
- *Full rebalance:* move every sector to its target. This is self-financing, because the Σ of rebalance amounts is 0.
- *Out-of-band only:* trade only flagged sectors. If the flagged buys and sells do not net to zero, the larger side is scaled down so the plan needs no new cash and leaves no idle cash.
- *Invest new cash (no sells):* for a contribution C, compute the post-contribution target `(T + C)·target%` and each sector's shortfall. If C is smaller than the total shortfall, C is split in proportion to the shortfalls. Otherwise every shortfall is filled and the remainder is split by target weight. Because nothing is sold, this mode never realizes a capital gain.

**Step 3: Instrument selection (SQL + algorithm).** A ranked candidate query joins Assets with the portfolio's Holdings and the owner's Watchlist. It assigns a `source_rank` (1 = held, 2 = watchlisted, 3 = sector fund, 4 = other) and orders the candidates with `ROW_NUMBER() OVER (PARTITION BY sector …)`.
- **Sells are tax-aware.** Held positions in an overweight sector are sold in ascending order of unrealized gain %. Positions at a loss are sold first (tax-loss harvesting), then those with the smallest gains. The page reports the estimated realized gain.
- **Buys** go to existing positions in proportion to their current value. If the sector is not held, they go to up to two watchlist ideas; otherwise to a sector ETF.
- Units are whole shares for stocks and funds and 4 decimal places for crypto. In cash mode, units are floored so the plan never spends more than the contribution.

**Step 4: Projection.** The trades (with rounding) are applied to the sector values and the allocation is recomputed. The page shows each sector's "after" percentage and the drift score before and after. For example, alice_chen's *Growth Engine* goes from **18.71 % to 0.11 %**.

**Step 5: Atomic execution.** "Execute rebalance" inserts every suggested trade as a transaction inside **one** database transaction. The trigger updates the holdings row by row. If any trade is invalid (for example, an oversell because data changed meanwhile), the whole rebalance rolls back.

**Why it is advanced.**
1. *Technically:*
   - a view with GROUP BY, a FULL OUTER JOIN and a window function;
   - a ranked candidate query with conditional ordering;
   - a three-mode allocation algorithm;
   - discrete share rounding with re-projection;
   - transactional execution driven by a trigger.
2. *Useful:* it turns "you are 17 points overweight in Broad Market" into "sell 34 QQQ; buy 14 MSFT, 19 UNH, …".
3. *Novel:* the tax-aware ordering and the use of the user's own watchlist do not exist in the free tools we surveyed.

### 3.5 Web interface
The interface has these pages: Dashboard, Portfolios, Portfolio detail, Transactions, Assets, Watchlist, Drift Advisor, SQL Showcase and Users. A navbar "Viewing as" selector switches the active user; the app has no authentication, because that is out of scope. Every list is a responsive Bootstrap table, every entity has insert, update and delete forms, and destructive actions ask for confirmation.

The Drift Advisor visualizes each sector as a bar with:
- the drift band (shaded);
- the target (a vertical tick);
- the actual weight (a fill colored by status);
- the projected weight after rebalancing (a dot).

A "How it works" panel shows the exact SQL used.

### 3.6 Testing
`tests/smoke_test.py` reseeds the database and drives the Flask test client through:
- every page;
- every portfolio in all three advisor modes;
- each insert, update and delete path;
- every constraint-violation path: duplicate username, oversell, dividend on a position not held, targets not summing to 100, duplicate watch.

It also asserts the trigger's arithmetic (10 shares at $150 plus 10 at $200 give an average cost of $175.00), that holdings are recomputed after a transaction is edited or deleted, and that executing a rebalance brings "sectors out of band" to 0. All 28 checks pass. Running `seed.py` again restores a clean, deterministic state for the demo.

### 3.7 Screenshots
All screenshots use the seeded demo data.

![Dashboard](docs/screenshots/01-dashboard.png)
*Figure 2. Dashboard for alice_chen: totals across portfolios, drift status per portfolio, recent activity and sector exposure.*

![Portfolio detail](docs/screenshots/02-portfolio-detail.png)
*Figure 3. Portfolio detail, the multi-table join Portfolios ⋈ Holdings ⋈ Assets, with cost basis, market value, gain/loss and weight.*

![Transactions filtered](docs/screenshots/03-transactions-filtered.png)
*Figure 4. Transaction history filtered by type (dividend) and date range, with the insert form on the right.*

![Asset search](docs/screenshots/04-asset-search.png)
*Figure 5. Asset search: "bank" matches asset names through ILIKE; prices can be updated inline.*

![Oversell rejected](docs/screenshots/10-oversell-rejected.png)
*Figure 6. The ledger trigger rejects selling 100 MSFT when only 47 are held. The message comes from PL/pgSQL, not from Python.*

![Target allocations](docs/screenshots/05-target-allocations.png)
*Figure 7. Target allocation editor. All changes are saved in one transaction and rolled back unless the targets total 100 %.*

![Drift Advisor, full rebalance](docs/screenshots/06-drift-full.png)
*Figure 8. Drift Advisor in full-rebalance mode for Growth Engine: drift score 18.71 % → 0.11 %, with tax-aware sells and share-level buys.*

![Drift Advisor, invest new cash](docs/screenshots/07-drift-cash.png)
*Figure 9. Invest-new-cash mode for Dividend Machine: $10,000 is split across underweight sectors in proportion to their shortfall, with no sells.*

![Drift Advisor, watchlist buys](docs/screenshots/08-drift-watchlist.png)
*Figure 10. diego_ramirez holds no Fixed Income, so the advisor buys TIP and TLT from his watchlist.*

![SQL Showcase](docs/screenshots/09-sql-showcase.png)
*Figure 11. SQL Showcase: each analytical query is shown next to its live result.*

---

## 4. Experiences

### 4.1 What we learned
- **Derived data needs an owner** (Rudra). Our first design let the application update holdings directly when a transaction was added. Deleting or editing an old transaction then left holdings wrong. Moving the logic into a trigger made the database guarantee consistency for every client, including someone typing SQL into `psql`.
- **Constraints belong in the database, not only in forms** (Rudra). CHECK, UNIQUE and foreign-key constraints caught bad input that our forms did not anticipate, and translating their error codes into readable messages was less work than duplicating every rule in Python.
- **Parameterized SQL without an ORM** (Garrett). Writing every statement by hand made us think about exactly which joins each page needs. Building optional filters safely meant binding every value as a parameter and whitelisting the few things that cannot be parameters, such as `ORDER BY` columns.
- **Window functions remove round trips** (Garrett). Portfolio totals, weights, running dividend totals and candidate ranking each became one query instead of a query per row.
- **FULL OUTER JOIN is the right join for "compare two sets"** (Ahmet). An inner join silently dropped sectors that were held without a target, which are exactly the sectors that are most overweight.
- **Transactions are a user-facing feature** (Ahmet). Validating "targets sum to 100 %" and executing a multi-trade rebalance both rely on all-or-nothing semantics; a half-executed rebalance would be worse than none.

### 4.2 Hard problems and how we solved them
- **Rounding drift:** whole-share rounding means a "perfect" plan is not exactly perfect. We re-project the allocation after rounding and display the real resulting drift. Cash mode floors units so it never overspends.
- **Out-of-band plans that are not self-financing:** when only the flagged sectors are traded, buys and sells rarely balance. We scale the larger side so the plan is cash-neutral, and explain this on the page.
- **Cascades inside a trigger:** deleting a portfolio cascades to its transactions, which fires the trigger, which tried to rebuild holdings for a portfolio that was being deleted. The function now returns early when the portfolio no longer exists.
- **Realistic sample data:** random buys produced portfolios with no relationship to their targets. Generating them from a strategy, with sector-specific historical growth, produced believable drift.

### 4.3 Extending to a mature system
- Live prices from a market-data API with a `price_history` table, enabling time-series drift charts and performance attribution.
- Tax-lot (FIFO / specific-ID) accounting instead of average cost, with short-term vs. long-term gain classification and wash-sale detection.
- A `sectors` reference table and multi-level classification (asset class → sector → industry).
- Authentication and row-level security, so each user sees only their own data.
- Scheduled drift alerts by e-mail; materialized views refreshed when prices update.
- An optimization-based rebalancer (for example, integer programming that minimizes tax plus trading cost under band constraints).

---

## 5. Labor Division
The work was split evenly into three parts: the database layer, the web application, and the advanced function. Each member also wrote the report sections for their part and presents that part of the demo.

| Member | Code | Report sections | Demo segment |
|---|---|---|---|
| **Rudra** | `schema.sql` (7 tables, constraints, indexes), the `recompute_holding` trigger, the `v_holding_values` and `v_sector_allocation` views, `seed.py` (asset universe, strategy-based transaction generator) | §2 Database Design, §3.2 Data | Intro, inserts, and the constraint/trigger demo (≈ 5 min) |
| **Garrett** | Flask application structure and database helpers, CRUD routes and templates for users, portfolios, holdings, transactions, assets and the watchlist, search and filters, the SQL Showcase queries, UI styling | §3.1 Platform, §3.3 Application logic, §3.5 Web interface | Search, multi-table join, interesting queries, updates and deletes (≈ 5 min) |
| **Ahmet** | Drift Advisor: sector planning in three modes, candidate-ranking query, tax-aware sell and watchlist-aware buy selection, projection and atomic execution, `drift.html` visualization, target allocation editor, `tests/smoke_test.py` | §1 Introduction, §3.4 Advanced function, §3.6 Testing, §4 Experiences | Drift Advisor (≈ 5 min) |

**Shared work:** all three members designed the ER model and relational schema together in Stages 2–3, reviewed each other's code, and edited the final report.

---

## 6. References
1. PostgreSQL Global Development Group. *PostgreSQL 16 Documentation*: Window Functions, Triggers, PL/pgSQL, Constraints. https://www.postgresql.org/docs/16/
2. Pallets Projects. *Flask Documentation* (3.x). https://flask.palletsprojects.com/
3. Psycopg Team. *psycopg2 Documentation*: Passing parameters to SQL queries. https://www.psycopg.org/docs/
4. Bootstrap Team. *Bootstrap 5.3 Documentation*. https://getbootstrap.com/docs/5.3/
5. Silberschatz, A., Korth, H. F., Sudarshan, S. *Database System Concepts*, 7th ed. McGraw-Hill, 2019 (ER modeling, normalization, transactions).
6. Vanguard Research. *Best practices for portfolio rebalancing* (2022). Discusses threshold vs. calendar rebalancing and drift bands.
7. Internal Revenue Service. *Publication 550: Investment Income and Expenses* (capital gains, wash sales).
