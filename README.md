# QueryCapital

Investment portfolio management and analysis system: CSCI 3443 Database Systems, Fall 2026 (Stage 4).

Users manage several portfolios (brokerage / retirement / crypto), track holdings across stocks, ETFs, bond funds and crypto, log buy/sell/dividend transactions, keep a watchlist, and set target sector allocations. The **advanced function** is the **Portfolio Drift Detection & Rebalancing Advisor**. It compares actual sector weights with the targets, flags sectors outside their drift band, and produces a concrete trade list that is tax-aware and uses whole shares. The trade list can then be executed atomically.

**Stack:** PostgreSQL 16 · Python 3.12 · Flask · psycopg2 (raw parameterized SQL, no ORM) · Jinja2 · Bootstrap 5. Bootstrap is vendored in `static/vendor`, so the app works offline.

---

## 1. Setup

### Prerequisites
- PostgreSQL 16 running locally (`brew install postgresql@16`, the EDB installer on Windows, or `apt install postgresql`)
- Python 3.12+

### Create the database
```bash
createdb querycapital
```
On Linux you may need to create a role first:
```bash
sudo -u postgres createuser -s $USER
```

### Install Python dependencies
```bash
python -m venv .venv
```
```bash
source .venv/bin/activate        # Windows: .venv\Scripts\activate
```
```bash
pip install -r requirements.txt
```

### Point the app at the database (only if the default doesn't work)
The default connection string is `dbname=querycapital`: local socket, your OS username, no password. Otherwise set:
```bash
export DATABASE_URL="postgresql://USER:PASSWORD@localhost:5432/querycapital"
```

### Create the schema and load sample data
`seed.py` runs `schema.sql` first, so this one command resets everything:
```bash
python seed.py
```
To create only the empty schema:
```bash
psql -d querycapital -f schema.sql
```

### Run
```bash
python app.py
```
Open <http://127.0.0.1:5000>. Use the **"Viewing as"** dropdown in the navbar to switch between sample users. Every seeded user's password is `password123`. The app has no login screen; passwords are stored as salted hashes to show the column in use.

> Before a demo, run `python seed.py` again to get a clean, deterministic dataset.

---

## 2. Project structure
```
querycapital/
├── app.py                 Flask app: routes, all SQL, drift/rebalancing algorithm
├── schema.sql             7 tables, constraints, indexes, trigger, 2 views
├── seed.py                Deterministic realistic data generator
├── requirements.txt
├── templates/
│   ├── base.html          Layout, navbar, user switcher, flash messages
│   ├── index.html         Dashboard
│   ├── portfolios.html    List / create / delete portfolios
│   ├── portfolio_detail.html  Holdings (Portfolios ⋈ Holdings ⋈ Assets), add holding
│   ├── edit_holding.html  Modify a holding
│   ├── transactions.html  Filtered history, add / edit / delete transactions
│   ├── assets.html        Search assets, add asset, update price, watch
│   ├── watchlist.html     Watchlist add / remove
│   ├── edit_allocations.html  Target allocation editor (atomic, must total 100 %)
│   ├── drift.html         Drift Detection & Rebalancing Advisor
│   ├── queries.html       SQL showcase (7 interesting queries, run live)
│   └── users.html         User create / edit / delete
├── static/style.css
├── static/vendor/         Bootstrap 5.3.3 + Bootstrap Icons (offline)
├── tests/smoke_test.py    End-to-end test (reseeds the DB; 28 checks)
├── docs/screenshots/      Screenshots used in the report
├── DEMO_SCRIPT.md         15-minute demo walkthrough
└── REPORT.md              Final report
```

---

## 3. Database design

| Table | Key points |
|---|---|
| `users` | `username`, `email` UNIQUE; email CHECK |
| `portfolios` | FK → users ON DELETE CASCADE; `account_type` CHECK IN (brokerage, retirement, crypto); UNIQUE(user_id, portfolio_name) |
| `assets` | `ticker` UNIQUE; `asset_type` CHECK IN (stock, ETF, crypto, bond); price ≥ 0 |
| `holdings` | FK → portfolios (CASCADE), assets (RESTRICT); UNIQUE(portfolio_id, asset_id); quantity > 0 |
| `transactions` | FK → portfolios (CASCADE), assets (RESTRICT); type CHECK IN (buy, sell, dividend); quantity > 0 |
| `watchlist` | UNIQUE(user_id, asset_id) |
| `target_allocations` | UNIQUE(portfolio_id, sector); 0 ≤ target ≤ 100; threshold > 0 |

**Ledger trigger.** `transactions` is the source of truth. An `AFTER INSERT OR UPDATE OR DELETE` trigger calls `recompute_holding(portfolio, asset)`, a PL/pgSQL function that:
- replays that position's ledger in date order;
- keeps a weighted-average cost basis;
- upserts or deletes the `holdings` row.

Overselling, or recording a dividend on a position not held at that date, raises an error and rolls the statement back. This also means a buy cannot be deleted when later sells depend on it.

**Views.**
- `v_holding_values`: every holding valued at current price (Holdings ⋈ Assets).
- `v_sector_allocation`: actual vs. target per (portfolio, sector). It uses GROUP BY aggregation, a FULL OUTER JOIN with targets, a window `SUM() OVER (PARTITION BY portfolio_id)`, and a CASE that classifies sectors as OVERWEIGHT / UNDERWEIGHT / ON TARGET.

**Indexes** cover every foreign key and the common filters (transaction date, sector, asset type), in addition to the indexes created by the UNIQUE constraints.

---

## 4. Feature → requirement map

| Demo requirement | Where |
|---|---|
| Insert | Users, Portfolios, Add holding, Transactions, Assets, Watchlist, Target allocations |
| Search & list | Assets (ticker/name ILIKE, sector, type, sort), Transactions (portfolio, type, date range, ticker), Holdings (sortable) |
| Multi-table join | Portfolio page (Portfolios ⋈ Holdings ⋈ Assets); SQL Showcase (4-table joins) |
| Interesting queries | **SQL Showcase** page: 7 queries with CTEs, window functions, FILTER, anti-joins, EXISTS |
| Update | Edit user profile, rename portfolio, modify holding, edit transaction, update asset price, target allocations |
| Delete | Watchlist item, transaction (with trigger recompute), portfolio (cascade), user (cascade), target rows |
| Advanced | **Drift Advisor**: 3 strategies, tax-aware sells, watchlist-aware buys, before/after projection, atomic execution |

---

## 5. Drift Advisor algorithm (summary)
1. **Detect.** `v_sector_allocation` gives actual %, target %, drift (percentage points) and status for each sector.
2. **Plan dollars per sector.**
   - *Full rebalance:* move every sector to its target.
   - *Out-of-band only:* trade only the flagged sectors, scaled so the sells fund the buys.
   - *Invest new cash:* no sells; the contribution is split in proportion to each sector's shortfall versus the post-contribution target.
3. **Pick instruments.** A ranked SQL query (`ROW_NUMBER() OVER (PARTITION BY sector …)`) prefers, in order:
   1. assets already held;
   2. assets on the owner's watchlist;
   3. a sector fund.
   Sells go lowest-gain-first, so losses are harvested first and realized taxable gains are minimized. Units are whole shares (crypto: 4 decimal places).
4. **Project.** The page re-computes the allocation after the trades and reports the drift score before and after (Σ|drift| / 2).
5. **Execute.** All trades are inserted in one database transaction. The trigger updates the holdings, and any failure rolls back the whole rebalance.
