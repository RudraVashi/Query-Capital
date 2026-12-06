"""
QueryCapital end-to-end smoke test.

Resets the database with seed.py, then drives the Flask test client through
every page, every insert/update/delete path, every constraint-violation path,
and a full rebalance execution. Run from the project root:

    python tests/smoke_test.py

WARNING: this reseeds the database named by $DATABASE_URL (default "dbname=querycapital").
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
subprocess.run([sys.executable, os.path.join(ROOT, "seed.py")], check=True, stdout=subprocess.DEVNULL)

import psycopg2  # noqa: E402
from app import DSN, app  # noqa: E402

client = app.test_client()
conn = psycopg2.connect(DSN)
conn.autocommit = True
cur = conn.cursor()


def get(url, expect=200):
    r = client.get(url)
    assert r.status_code == expect, (url, r.status_code)
    return r.data.decode()


def post(url, data):
    r = client.post(url, data=data, follow_redirects=True)
    assert r.status_code == 200, (url, r.status_code)
    msgs = re.findall(r'alert alert-(\w+)[^>]*>\s*(.*?)<button', r.data.decode(), re.S)
    return r.data.decode(), msgs


def expect_flash(url, data, category, fragment):
    _, msgs = post(url, data)
    assert any(c == category and fragment in m for c, m in msgs), (url, msgs)
    print(f"  ok  {category:<8} {fragment}")


def holdings(pid):
    cur.execute("""SELECT a.ticker, h.quantity::float, h.avg_cost_basis::float
                   FROM holdings h JOIN assets a USING (asset_id)
                   WHERE portfolio_id = %s ORDER BY a.ticker""", (pid,))
    return cur.fetchall()


print("GET every page")
for u in ["/", "/users", "/users/1/edit", "/portfolios", "/portfolios/1", "/portfolios/1?sort=gain_pct",
          "/holdings/1/edit", "/transactions",
          "/transactions?type=dividend&date_from=2025-01-01&date_to=2025-12-31", "/transactions?ticker=v",
          "/transactions/1/edit", "/assets", "/assets?q=bank", "/assets?sector=Energy&sort=holders",
          "/watchlist", "/portfolios/1/allocations", "/drift", "/queries"]:
    get(u)
cur.execute("SELECT portfolio_id FROM portfolios")
for (pid,) in cur.fetchall():
    for mode in ["full", "threshold", "cash&cash=2500", "cash&cash=900000"]:
        get(f"/drift?portfolio_id={pid}&mode={mode}")
get("/portfolios/99999", 404)
print("  ok  all pages render")

print("Insert / constraints")
expect_flash("/users", {"username": "demo_user", "email": "demo@example.com", "password": "x"}, "success", "created")
expect_flash("/users", {"username": "demo_user", "email": "demo2@example.com", "password": "x"}, "danger", "already exists")
cur.execute("SELECT user_id FROM users WHERE username = 'demo_user'")
uid = cur.fetchone()[0]
client.post("/switch-user", data={"user_id": uid})
expect_flash("/portfolios", {"portfolio_name": "Demo Port", "account_type": "brokerage"}, "success", "created")
cur.execute("SELECT portfolio_id FROM portfolios WHERE user_id = %s", (uid,))
pid = cur.fetchone()[0]
alloc = f"/portfolios/{pid}/allocations"
expect_flash(alloc, {"new_sector": ["Technology", "Healthcare", ""], "new_target": ["60", "30", ""],
                     "new_threshold": ["5", "5", ""]}, "danger", "must add up to 100%")
expect_flash(alloc, {"new_sector": ["Technology", "Healthcare", "Energy"], "new_target": ["60", "30", "10"],
                     "new_threshold": ["5", "5", ""]}, "success", "saved")
cur.execute("SELECT ticker, asset_id FROM assets")
aid = dict(cur.fetchall())
expect_flash(f"/portfolios/{pid}/holdings", {"asset_id": aid["AAPL"], "quantity": "10", "price_per_unit": "150",
                                             "transaction_date": "2025-01-10"}, "success", "Holding added")
txn = {"portfolio_id": pid, "transaction_date": "2025-06-10"}
expect_flash("/transactions", {**txn, "asset_id": aid["AAPL"], "transaction_type": "buy", "quantity": "10",
                               "price_per_unit": "200"}, "success", "recorded")
assert holdings(pid) == [("AAPL", 20.0, 175.0)], holdings(pid)
print("  ok  trigger: weighted average cost 175.00")
expect_flash("/transactions", {**txn, "asset_id": aid["AAPL"], "transaction_type": "sell", "quantity": "50",
                               "price_per_unit": "200"}, "danger", "Cannot sell")
expect_flash("/transactions", {**txn, "asset_id": aid["CVX"], "transaction_type": "dividend", "quantity": "5",
                               "price_per_unit": "1"}, "danger", "position not held")
expect_flash("/transactions", {**txn, "asset_id": aid["UNH"], "transaction_type": "buy", "quantity": "5",
                               "price_per_unit": "500"}, "success", "recorded")

print("Update / delete via the ledger")
cur.execute("SELECT transaction_id FROM transactions WHERE portfolio_id = %s ORDER BY transaction_id", (pid,))
tids = [r[0] for r in cur.fetchall()]
expect_flash(f"/transactions/{tids[0]}/delete", {}, "warning", "deleted")
assert ("AAPL", 10.0, 200.0) in holdings(pid), holdings(pid)
expect_flash(f"/transactions/{tids[1]}/edit", {**txn, "asset_id": aid["AAPL"], "transaction_type": "buy",
                                               "quantity": "20", "price_per_unit": "100"}, "success", "updated")
assert ("AAPL", 20.0, 100.0) in holdings(pid), holdings(pid)
print("  ok  holdings recomputed after delete and edit")

print("Drift advisor: execute full rebalance")
page = get(f"/drift?portfolio_id={pid}&mode=full")
trades = re.findall(r'name="action" value="(\w+)"><input type="hidden" name="asset_id" value="(\d+)">\s*'
                    r'<input type="hidden" name="units" value="([\d.]+)"><input type="hidden" name="price" value="([\d.]+)">', page)
assert trades, "expected suggested trades"
expect_flash(f"/drift/{pid}/execute", {k: [t[i] for t in trades] for i, k in enumerate(["action", "asset_id", "units", "price"])},
             "success", "Rebalance executed")
page = get(f"/drift?portfolio_id={pid}&mode=full")
flagged = re.search(r'Sectors out of band</div>\s*<div class="stat-value[^"]*">(\d+)', page).group(1)
assert flagged == "0", flagged
print("  ok  0 sectors out of band after execution")

print("Remaining update / delete paths")
expect_flash("/assets", {"ticker": "pltr", "asset_name": "Palantir", "sector": "Technology", "asset_type": "stock",
                         "current_price": "75"}, "success", "PLTR added")
expect_flash(f"/assets/{aid['AAPL']}/price", {"current_price": "250"}, "success", "price updated")
expect_flash("/watchlist", {"asset_id": aid["ORCL"]}, "success", "added to your watchlist")
expect_flash("/watchlist", {"asset_id": aid["ORCL"]}, "danger", "already exists")
cur.execute("SELECT watchlist_id FROM watchlist WHERE user_id = %s", (uid,))
expect_flash(f"/watchlist/{cur.fetchone()[0]}/delete", {}, "warning", "removed")
cur.execute("SELECT holding_id FROM holdings WHERE portfolio_id = %s LIMIT 1", (pid,))
expect_flash(f"/holdings/{cur.fetchone()[0]}/edit", {"quantity": "3", "avg_cost_basis": "99"}, "success", "manual override")
expect_flash(f"/portfolios/{pid}/reconcile", {}, "info", "rebuilt")
expect_flash(f"/users/{uid}/edit", {"username": "demo_user2", "email": "demo@example.com", "password": ""}, "success", "updated")
expect_flash(f"/portfolios/{pid}/edit", {"portfolio_name": "Demo Renamed", "account_type": "retirement"}, "success", "updated")
expect_flash(f"/portfolios/{pid}/delete", {}, "warning", "cascaded")
expect_flash(f"/users/{uid}/delete", {}, "warning", "CASCADE")

print("\nAll smoke tests passed. Run `python seed.py` to restore the demo data.")
