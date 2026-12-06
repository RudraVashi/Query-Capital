"""
QueryCapital — Flask application (CSCI 3443 Database Systems, Stage 4)

All database access uses raw, parameterized SQL through psycopg2 (no ORM).

Run:
    export DATABASE_URL="dbname=querycapital"      # optional, this is the default
    python app.py                                   # http://127.0.0.1:5000
"""

import math
import os
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, InvalidOperation

import psycopg2
import psycopg2.errors
import psycopg2.extras
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import generate_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "querycapital-dev-secret")
DSN = os.environ.get("DATABASE_URL", "dbname=querycapital")

ACCOUNT_TYPES = ["brokerage", "retirement", "crypto"]
ASSET_TYPES = ["stock", "ETF", "crypto", "bond"]
TXN_TYPES = ["buy", "sell", "dividend"]


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------
def get_conn():
    if "conn" not in g:
        g.conn = psycopg2.connect(DSN, cursor_factory=psycopg2.extras.RealDictCursor)
    return g.conn


@app.teardown_appcontext
def close_conn(exc):
    conn = g.pop("conn", None)
    if conn is not None:
        if exc is not None:
            conn.rollback()
        conn.close()


def query(sql, params=None, one=False):
    """Run a read-only SELECT and return dict rows."""
    conn = get_conn()
    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    conn.commit()  # end the implicit read transaction
    return (rows[0] if rows else None) if one else rows


@contextmanager
def tx():
    """A write transaction: commits on success, rolls back on any exception."""
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def db_error_message(e):
    """Turn a psycopg2 error into a short message suitable for flash()."""
    if isinstance(e, psycopg2.errors.UniqueViolation):
        return "That record already exists (unique constraint: %s)." % (e.diag.constraint_name or "")
    if isinstance(e, psycopg2.errors.ForeignKeyViolation):
        return "That record is still referenced elsewhere (%s)." % (e.diag.constraint_name or "")
    if isinstance(e, psycopg2.errors.CheckViolation):
        return e.diag.message_primary or "A check constraint was violated."
    if isinstance(e, psycopg2.Error) and e.diag.message_primary:
        return e.diag.message_primary
    return str(e)


def to_decimal(value, field, minimum=None, allow_zero=True):
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, AttributeError):
        raise ValueError(f"{field} must be a number.")
    if not d.is_finite():
        raise ValueError(f"{field} must be a number.")
    if minimum is not None and (d < minimum or (not allow_zero and d == 0)):
        raise ValueError(f"{field} must be {'greater than' if not allow_zero else 'at least'} {minimum}.")
    return d


# ---------------------------------------------------------------------------
# "Current user" — a simple user switcher stored in the session (no auth)
# ---------------------------------------------------------------------------
def current_user():
    uid = session.get("user_id")
    user = None
    if uid:
        user = query("SELECT user_id, username, email FROM users WHERE user_id = %s", (uid,), one=True)
    if user is None:
        user = query("SELECT user_id, username, email FROM users ORDER BY user_id LIMIT 1", one=True)
        session["user_id"] = user["user_id"] if user else None
    return user


def get_portfolio(portfolio_id):
    """Fetch a portfolio (with its owner's username) or 404.
    Opening someone else's portfolio makes its owner the active user, so the
    navbar and portfolio pickers stay consistent."""
    p = query("""SELECT p.*, u.username
                 FROM portfolios p JOIN users u ON u.user_id = p.user_id
                 WHERE p.portfolio_id = %s""", (portfolio_id,), one=True)
    if p is None:
        abort(404)
    session["user_id"] = p["user_id"]
    return p


@app.context_processor
def inject_globals():
    return {
        "all_users": query("SELECT user_id, username FROM users ORDER BY username"),
        "me": current_user(),
        "today": date.today().isoformat(),
    }


@app.post("/switch-user")
def switch_user():
    session["user_id"] = int(request.form["user_id"])
    return redirect(request.referrer or url_for("index"))


# ---------------------------------------------------------------------------
# Jinja filters
# ---------------------------------------------------------------------------
@app.template_filter("money")
def money(v):
    if v is None:
        return "—"
    v = float(v)
    return ("-$" if v < 0 else "$") + f"{abs(v):,.2f}"


@app.template_filter("pct")
def pct(v, signed=False):
    if v is None:
        return "—"
    v = float(v)
    return (f"{v:+.2f}%" if signed else f"{v:.2f}%")


@app.template_filter("qty")
def qty(v):
    if v is None:
        return "—"
    v = float(v)
    return f"{v:,.0f}" if v == int(v) else f"{v:,.4f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------
@app.get("/")
def index():
    me = current_user()
    if me is None:
        return render_template("index.html", portfolios=[], totals=None, recent=[], watch_count=0, sectors=[])
    portfolios = query("""
        SELECT p.portfolio_id, p.portfolio_name, p.account_type,
               COUNT(hv.holding_id)                  AS n_holdings,
               COALESCE(SUM(hv.market_value), 0)     AS market_value,
               COALESCE(SUM(hv.cost_value), 0)       AS cost_value,
               COALESCE(SUM(hv.unrealized_gain), 0)  AS gain,
               (SELECT COUNT(*) FROM v_sector_allocation s
                 WHERE s.portfolio_id = p.portfolio_id AND s.status <> 'ON TARGET') AS flagged
        FROM portfolios p
        LEFT JOIN v_holding_values hv ON hv.portfolio_id = p.portfolio_id
        WHERE p.user_id = %s
        GROUP BY p.portfolio_id
        ORDER BY market_value DESC""", (me["user_id"],))
    totals = {
        "value": sum(p["market_value"] for p in portfolios),
        "cost": sum(p["cost_value"] for p in portfolios),
    }
    totals["gain"] = totals["value"] - totals["cost"]
    totals["gain_pct"] = (totals["gain"] / totals["cost"] * 100) if totals["cost"] else 0
    totals["income"] = query("""
        SELECT COALESCE(SUM(t.quantity * t.price_per_unit), 0) AS income
        FROM transactions t JOIN portfolios p ON p.portfolio_id = t.portfolio_id
        WHERE p.user_id = %s AND t.transaction_type = 'dividend'
          AND t.transaction_date >= date_trunc('year', CURRENT_DATE)""", (me["user_id"],), one=True)["income"]
    sectors = query("""
        SELECT hv.sector, SUM(hv.market_value) AS value,
               ROUND(100 * SUM(hv.market_value) / NULLIF(SUM(SUM(hv.market_value)) OVER (), 0), 2) AS pct
        FROM v_holding_values hv JOIN portfolios p ON p.portfolio_id = hv.portfolio_id
        WHERE p.user_id = %s
        GROUP BY hv.sector ORDER BY value DESC""", (me["user_id"],))
    recent = query("""
        SELECT t.transaction_date, t.transaction_type, t.quantity, t.price_per_unit,
               a.ticker, p.portfolio_name
        FROM transactions t
        JOIN portfolios p ON p.portfolio_id = t.portfolio_id
        JOIN assets a     ON a.asset_id = t.asset_id
        WHERE p.user_id = %s
        ORDER BY t.transaction_date DESC, t.transaction_id DESC LIMIT 8""", (me["user_id"],))
    watch_count = query("SELECT COUNT(*) AS n FROM watchlist WHERE user_id = %s", (me["user_id"],), one=True)["n"]
    return render_template("index.html", portfolios=portfolios, totals=totals, recent=recent,
                           watch_count=watch_count, sectors=sectors)


# ---------------------------------------------------------------------------
# Users  (insert / update / delete)
# ---------------------------------------------------------------------------
@app.get("/users")
def users():
    rows = query("""
        SELECT u.user_id, u.username, u.email, u.created_at,
               COUNT(DISTINCT p.portfolio_id) AS n_portfolios,
               COUNT(DISTINCT w.watchlist_id) AS n_watch
        FROM users u
        LEFT JOIN portfolios p ON p.user_id = u.user_id
        LEFT JOIN watchlist  w ON w.user_id = u.user_id
        GROUP BY u.user_id ORDER BY u.user_id""")
    return render_template("users.html", users=rows, edit=None)


@app.post("/users")
def create_user():
    f = request.form
    try:
        if not f.get("username", "").strip() or not f.get("email", "").strip() or not f.get("password"):
            raise ValueError("Username, email and password are required.")
        with tx() as cur:
            cur.execute("""INSERT INTO users (username, email, password_hash)
                           VALUES (%s, %s, %s) RETURNING user_id""",
                        (f["username"].strip(), f["email"].strip(), generate_password_hash(f["password"])))
            uid = cur.fetchone()["user_id"]
        flash(f"User '{f['username']}' created (id {uid}).", "success")
    except (ValueError, psycopg2.Error) as e:
        flash(db_error_message(e) if isinstance(e, psycopg2.Error) else str(e), "danger")
    return redirect(url_for("users"))


@app.route("/users/<int:user_id>/edit", methods=["GET", "POST"])
def edit_user(user_id):
    user = query("SELECT user_id, username, email, created_at FROM users WHERE user_id = %s", (user_id,), one=True)
    if user is None:
        abort(404)
    if request.method == "POST":
        f = request.form
        try:
            with tx() as cur:
                cur.execute("UPDATE users SET username = %s, email = %s WHERE user_id = %s",
                            (f["username"].strip(), f["email"].strip(), user_id))
                if f.get("password"):
                    cur.execute("UPDATE users SET password_hash = %s WHERE user_id = %s",
                                (generate_password_hash(f["password"]), user_id))
            flash("Profile updated.", "success")
            return redirect(url_for("users"))
        except psycopg2.Error as e:
            flash(db_error_message(e), "danger")
    return render_template("users.html", users=None, edit=user)


@app.post("/users/<int:user_id>/delete")
def delete_user(user_id):
    with tx() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s RETURNING username", (user_id,))
        row = cur.fetchone()
    if row:
        flash(f"User '{row['username']}' deleted along with their portfolios and watchlist (ON DELETE CASCADE).", "warning")
    if session.get("user_id") == user_id:
        session.pop("user_id")
    return redirect(url_for("users"))


# ---------------------------------------------------------------------------
# Portfolios
# ---------------------------------------------------------------------------
@app.get("/portfolios")
def portfolios():
    me = current_user()
    rows = query("""
        SELECT p.portfolio_id, p.portfolio_name, p.account_type, p.created_at,
               COUNT(DISTINCT h.holding_id)     AS n_holdings,
               COUNT(DISTINCT t.transaction_id) AS n_txns,
               COALESCE((SELECT SUM(market_value) FROM v_holding_values hv
                          WHERE hv.portfolio_id = p.portfolio_id), 0) AS market_value
        FROM portfolios p
        LEFT JOIN holdings     h ON h.portfolio_id = p.portfolio_id
        LEFT JOIN transactions t ON t.portfolio_id = p.portfolio_id
        WHERE p.user_id = %s
        GROUP BY p.portfolio_id
        ORDER BY p.created_at""", (me["user_id"],)) if me else []
    return render_template("portfolios.html", portfolios=rows, account_types=ACCOUNT_TYPES)


@app.post("/portfolios")
def create_portfolio():
    me = current_user()
    f = request.form
    try:
        if f.get("account_type") not in ACCOUNT_TYPES or not f.get("portfolio_name", "").strip():
            raise ValueError("A name and a valid account type are required.")
        with tx() as cur:
            cur.execute("""INSERT INTO portfolios (user_id, portfolio_name, account_type)
                           VALUES (%s, %s, %s) RETURNING portfolio_id""",
                        (me["user_id"], f["portfolio_name"].strip(), f["account_type"]))
            pid = cur.fetchone()["portfolio_id"]
        flash(f"Portfolio '{f['portfolio_name']}' created. Next: set its target allocation.", "success")
        return redirect(url_for("edit_allocations", portfolio_id=pid))
    except (ValueError, psycopg2.Error) as e:
        flash(db_error_message(e) if isinstance(e, psycopg2.Error) else str(e), "danger")
        return redirect(url_for("portfolios"))


@app.post("/portfolios/<int:portfolio_id>/edit")
def edit_portfolio(portfolio_id):
    f = request.form
    try:
        if f.get("account_type") not in ACCOUNT_TYPES:
            raise ValueError("Invalid account type.")
        with tx() as cur:
            cur.execute("""UPDATE portfolios SET portfolio_name = %s, account_type = %s
                           WHERE portfolio_id = %s""",
                        (f["portfolio_name"].strip(), f["account_type"], portfolio_id))
        flash("Portfolio updated.", "success")
    except (ValueError, psycopg2.Error) as e:
        flash(db_error_message(e) if isinstance(e, psycopg2.Error) else str(e), "danger")
    return redirect(request.referrer or url_for("portfolio_detail", portfolio_id=portfolio_id))


@app.post("/portfolios/<int:portfolio_id>/delete")
def delete_portfolio(portfolio_id):
    with tx() as cur:
        cur.execute("""SELECT (SELECT COUNT(*) FROM holdings     WHERE portfolio_id = %(p)s) AS h,
                              (SELECT COUNT(*) FROM transactions WHERE portfolio_id = %(p)s) AS t""",
                    {"p": portfolio_id})
        c = cur.fetchone()
        cur.execute("DELETE FROM portfolios WHERE portfolio_id = %s RETURNING portfolio_name", (portfolio_id,))
        row = cur.fetchone()
    if row:
        flash(f"Deleted '{row['portfolio_name']}' — cascaded to {c['h']} holdings and {c['t']} transactions.", "warning")
    return redirect(url_for("portfolios"))


@app.get("/portfolios/<int:portfolio_id>")
def portfolio_detail(portfolio_id):
    p = get_portfolio(portfolio_id)
    sort = request.args.get("sort", "value")
    order_by = {
        "value": "market_value DESC", "gain": "unrealized_gain DESC", "gain_pct": "gain_pct DESC NULLS LAST",
        "ticker": "a.ticker", "sector": "a.sector, market_value DESC",
    }.get(sort, "market_value DESC")
    # Multi-table join: Portfolios ⋈ Holdings ⋈ Assets
    holdings = query(f"""
        SELECT h.holding_id, a.asset_id, a.ticker, a.asset_name, a.sector, a.asset_type,
               h.quantity, h.avg_cost_basis, a.current_price,
               ROUND(h.quantity * h.avg_cost_basis, 2)                     AS cost_value,
               ROUND(h.quantity * a.current_price, 2)                      AS market_value,
               ROUND(h.quantity * (a.current_price - h.avg_cost_basis), 2) AS unrealized_gain,
               ROUND(100 * (a.current_price - h.avg_cost_basis) / NULLIF(h.avg_cost_basis, 0), 2) AS gain_pct,
               ROUND(100 * h.quantity * a.current_price
                     / NULLIF(SUM(h.quantity * a.current_price) OVER (), 0), 2) AS weight_pct
        FROM portfolios p
        JOIN holdings h ON h.portfolio_id = p.portfolio_id
        JOIN assets   a ON a.asset_id     = h.asset_id
        WHERE p.portfolio_id = %s
        ORDER BY {order_by}""", (portfolio_id,))
    summary = query("""
        SELECT COALESCE(SUM(market_value), 0) AS value, COALESCE(SUM(cost_value), 0) AS cost,
               COALESCE(SUM(unrealized_gain), 0) AS gain
        FROM v_holding_values WHERE portfolio_id = %s""", (portfolio_id,), one=True)
    realized = query("""
        SELECT COALESCE(SUM(t.quantity * t.price_per_unit) FILTER (WHERE t.transaction_type = 'dividend'), 0) AS dividends,
               COALESCE(SUM(t.quantity * t.price_per_unit) FILTER (WHERE t.transaction_type = 'buy'), 0)      AS invested,
               COALESCE(SUM(t.quantity * t.price_per_unit) FILTER (WHERE t.transaction_type = 'sell'), 0)     AS proceeds,
               COUNT(*) AS n_txns
        FROM transactions t WHERE t.portfolio_id = %s""", (portfolio_id,), one=True)
    sectors = query("""SELECT sector, actual_value, actual_pct, target_pct, status
                       FROM v_sector_allocation WHERE portfolio_id = %s
                       ORDER BY actual_value DESC""", (portfolio_id,))
    assets = query("SELECT asset_id, ticker, asset_name, current_price FROM assets ORDER BY ticker")
    return render_template("portfolio_detail.html", p=p, holdings=holdings, summary=summary,
                           realized=realized, sectors=sectors, assets=assets, sort=sort,
                           account_types=ACCOUNT_TYPES)


@app.post("/portfolios/<int:portfolio_id>/holdings")
def add_holding(portfolio_id):
    """Add a position. Holdings are derived from the ledger, so a new holding is
    recorded as an opening 'buy' transaction; the trigger creates the holding row."""
    get_portfolio(portfolio_id)
    f = request.form
    try:
        q = to_decimal(f["quantity"], "Quantity", 0, allow_zero=False)
        price = to_decimal(f["price_per_unit"], "Cost per unit", 0)
        with tx() as cur:
            cur.execute("""INSERT INTO transactions
                           (portfolio_id, asset_id, transaction_type, quantity, price_per_unit, transaction_date)
                           VALUES (%s, %s, 'buy', %s, %s, %s)""",
                        (portfolio_id, int(f["asset_id"]), q, price, f.get("transaction_date") or date.today()))
        flash("Holding added (recorded as an opening buy transaction).", "success")
    except (ValueError, psycopg2.Error) as e:
        flash(db_error_message(e) if isinstance(e, psycopg2.Error) else str(e), "danger")
    return redirect(url_for("portfolio_detail", portfolio_id=portfolio_id))


@app.route("/holdings/<int:holding_id>/edit", methods=["GET", "POST"])
def edit_holding(holding_id):
    h = query("""SELECT h.*, a.ticker, a.asset_name, a.current_price, p.portfolio_name
                 FROM holdings h JOIN assets a USING (asset_id) JOIN portfolios p USING (portfolio_id)
                 WHERE h.holding_id = %s""", (holding_id,), one=True)
    if h is None:
        abort(404)
    if request.method == "POST":
        try:
            q = to_decimal(request.form["quantity"], "Quantity", 0, allow_zero=False)
            cost = to_decimal(request.form["avg_cost_basis"], "Average cost", 0)
            with tx() as cur:
                cur.execute("""UPDATE holdings SET quantity = %s, avg_cost_basis = %s
                               WHERE holding_id = %s""", (q, cost, holding_id))
            flash(f"{h['ticker']} holding updated (manual override).", "success")
            return redirect(url_for("portfolio_detail", portfolio_id=h["portfolio_id"]))
        except (ValueError, psycopg2.Error) as e:
            flash(db_error_message(e) if isinstance(e, psycopg2.Error) else str(e), "danger")
    ledger = query("""
        SELECT COALESCE(SUM(CASE transaction_type WHEN 'buy' THEN quantity
                                                  WHEN 'sell' THEN -quantity ELSE 0 END), 0) AS ledger_qty
        FROM transactions WHERE portfolio_id = %s AND asset_id = %s""",
                   (h["portfolio_id"], h["asset_id"]), one=True)
    return render_template("edit_holding.html", h=h, ledger=ledger)


@app.post("/portfolios/<int:portfolio_id>/reconcile")
def reconcile_portfolio(portfolio_id):
    """Rebuild every holding of a portfolio from its transaction ledger."""
    with tx() as cur:
        cur.execute("""SELECT recompute_holding(%(p)s, asset_id)
                       FROM (SELECT asset_id FROM transactions WHERE portfolio_id = %(p)s
                             UNION SELECT asset_id FROM holdings WHERE portfolio_id = %(p)s) x""",
                    {"p": portfolio_id})
    flash("Holdings rebuilt from the transaction ledger.", "info")
    return redirect(url_for("portfolio_detail", portfolio_id=portfolio_id))


# ---------------------------------------------------------------------------
# Transactions  (search with filters / insert / update / delete)
# ---------------------------------------------------------------------------
@app.get("/transactions")
def transactions():
    me = current_user()
    a = request.args
    where = ["p.user_id = %(uid)s"]
    params = {"uid": me["user_id"] if me else 0}
    if a.get("portfolio_id"):
        where.append("t.portfolio_id = %(pid)s"); params["pid"] = int(a["portfolio_id"])
    if a.get("type") in TXN_TYPES:
        where.append("t.transaction_type = %(type)s"); params["type"] = a["type"]
    if a.get("date_from"):
        where.append("t.transaction_date >= %(dfrom)s"); params["dfrom"] = a["date_from"]
    if a.get("date_to"):
        where.append("t.transaction_date <= %(dto)s"); params["dto"] = a["date_to"]
    if a.get("ticker"):
        where.append("a.ticker ILIKE %(ticker)s"); params["ticker"] = a["ticker"].strip() + "%"
    rows = query(f"""
        SELECT t.transaction_id, t.transaction_date, t.transaction_type, t.quantity, t.price_per_unit,
               ROUND(t.quantity * t.price_per_unit, 2) AS amount,
               a.ticker, a.asset_name, p.portfolio_id, p.portfolio_name
        FROM transactions t
        JOIN portfolios p ON p.portfolio_id = t.portfolio_id
        JOIN assets     a ON a.asset_id     = t.asset_id
        WHERE {' AND '.join(where)}
        ORDER BY t.transaction_date DESC, t.transaction_id DESC
        LIMIT 500""", params)
    totals = {k: sum(r["amount"] for r in rows if r["transaction_type"] == k) for k in TXN_TYPES}
    my_portfolios = query("SELECT portfolio_id, portfolio_name FROM portfolios WHERE user_id = %s ORDER BY portfolio_name",
                          (params["uid"],))
    assets = query("SELECT asset_id, ticker, asset_name, current_price FROM assets ORDER BY ticker")
    return render_template("transactions.html", rows=rows, totals=totals, f=a, portfolios=my_portfolios,
                           assets=assets, txn_types=TXN_TYPES, edit=None)


def _txn_values(f):
    if f.get("transaction_type") not in TXN_TYPES:
        raise ValueError("Invalid transaction type.")
    return (int(f["portfolio_id"]), int(f["asset_id"]), f["transaction_type"],
            to_decimal(f["quantity"], "Quantity", 0, allow_zero=False),
            to_decimal(f["price_per_unit"], "Price per unit", 0),
            f.get("transaction_date") or date.today())


@app.post("/transactions")
def create_transaction():
    try:
        vals = _txn_values(request.form)
        with tx() as cur:
            cur.execute("""INSERT INTO transactions
                           (portfolio_id, asset_id, transaction_type, quantity, price_per_unit, transaction_date)
                           VALUES (%s, %s, %s, %s, %s, %s) RETURNING transaction_id""", vals)
            tid = cur.fetchone()["transaction_id"]
        flash(f"Transaction #{tid} recorded; the holding was recalculated by the database trigger.", "success")
    except (ValueError, KeyError, psycopg2.Error) as e:
        flash(db_error_message(e) if isinstance(e, psycopg2.Error) else str(e), "danger")
    return redirect(request.referrer or url_for("transactions"))


@app.route("/transactions/<int:transaction_id>/edit", methods=["GET", "POST"])
def edit_transaction(transaction_id):
    t = query("""SELECT t.*, p.portfolio_name, p.user_id FROM transactions t JOIN portfolios p USING (portfolio_id)
                 WHERE t.transaction_id = %s""", (transaction_id,), one=True)
    if t is None:
        abort(404)
    session["user_id"] = t["user_id"]  # the portfolio picker lists the owner's portfolios
    if request.method == "POST":
        try:
            vals = _txn_values(request.form)
            with tx() as cur:
                cur.execute("""UPDATE transactions
                               SET portfolio_id = %s, asset_id = %s, transaction_type = %s,
                                   quantity = %s, price_per_unit = %s, transaction_date = %s
                               WHERE transaction_id = %s""", vals + (transaction_id,))
            flash(f"Transaction #{transaction_id} updated.", "success")
            return redirect(url_for("transactions"))
        except (ValueError, KeyError, psycopg2.Error) as e:
            flash(db_error_message(e) if isinstance(e, psycopg2.Error) else str(e), "danger")
    me = current_user()
    my_portfolios = query("SELECT portfolio_id, portfolio_name FROM portfolios WHERE user_id = %s ORDER BY portfolio_name",
                          (me["user_id"],))
    assets = query("SELECT asset_id, ticker, asset_name, current_price FROM assets ORDER BY ticker")
    return render_template("transactions.html", rows=None, edit=t, portfolios=my_portfolios,
                           assets=assets, txn_types=TXN_TYPES, f={}, totals={})


@app.post("/transactions/<int:transaction_id>/delete")
def delete_transaction(transaction_id):
    try:
        with tx() as cur:
            cur.execute("DELETE FROM transactions WHERE transaction_id = %s", (transaction_id,))
        flash(f"Transaction #{transaction_id} deleted; holding recalculated.", "warning")
    except psycopg2.Error as e:
        flash("Delete refused: " + db_error_message(e), "danger")
    return redirect(request.referrer or url_for("transactions"))


# ---------------------------------------------------------------------------
# Assets  (search / insert / update price)
# ---------------------------------------------------------------------------
@app.get("/assets")
def assets():
    a = request.args
    me = current_user()
    where, params = [], {"uid": me["user_id"] if me else 0}
    if a.get("q"):
        where.append("(x.ticker ILIKE %(q)s OR x.asset_name ILIKE %(qany)s)")
        params["q"] = a["q"].strip() + "%"
        params["qany"] = "%" + a["q"].strip() + "%"
    if a.get("sector"):
        where.append("x.sector = %(sector)s"); params["sector"] = a["sector"]
    if a.get("asset_type") in ASSET_TYPES:
        where.append("x.asset_type = %(atype)s"); params["atype"] = a["asset_type"]
    sort = {"ticker": "x.ticker", "price": "x.current_price DESC", "holders": "n_holders DESC, x.ticker",
            "sector": "x.sector, x.ticker"}.get(a.get("sort"), "x.ticker")
    rows = query(f"""
        SELECT x.*,
               (SELECT COUNT(DISTINCT p.user_id) FROM holdings h JOIN portfolios p USING (portfolio_id)
                 WHERE h.asset_id = x.asset_id) AS n_holders,
               EXISTS (SELECT 1 FROM watchlist w WHERE w.asset_id = x.asset_id AND w.user_id = %(uid)s) AS watched
        FROM assets x
        {('WHERE ' + ' AND '.join(where)) if where else ''}
        ORDER BY {sort}""", params)
    sectors = [r["sector"] for r in query("SELECT DISTINCT sector FROM assets ORDER BY sector")]
    return render_template("assets.html", rows=rows, sectors=sectors, asset_types=ASSET_TYPES, f=a)


@app.post("/assets")
def create_asset():
    f = request.form
    try:
        if f.get("asset_type") not in ASSET_TYPES:
            raise ValueError("Invalid asset type.")
        sector = (f.get("sector_new") or f.get("sector") or "").strip()
        if not sector:
            raise ValueError("Sector is required.")
        with tx() as cur:
            cur.execute("""INSERT INTO assets (ticker, asset_name, sector, asset_type, current_price)
                           VALUES (UPPER(%s), %s, %s, %s, %s)""",
                        (f["ticker"].strip(), f["asset_name"].strip(), sector, f["asset_type"],
                         to_decimal(f.get("current_price") or 0, "Price", 0)))
        flash(f"Asset {f['ticker'].upper()} added.", "success")
    except (ValueError, psycopg2.Error) as e:
        flash(db_error_message(e) if isinstance(e, psycopg2.Error) else str(e), "danger")
    return redirect(url_for("assets"))


@app.post("/assets/<int:asset_id>/price")
def update_price(asset_id):
    try:
        price = to_decimal(request.form["current_price"], "Price", 0)
        with tx() as cur:
            cur.execute("UPDATE assets SET current_price = %s WHERE asset_id = %s RETURNING ticker", (price, asset_id))
            t = cur.fetchone()["ticker"]
        flash(f"{t} price updated to ${price:,.2f} — every portfolio holding {t} is revalued instantly.", "success")
    except (ValueError, psycopg2.Error) as e:
        flash(db_error_message(e) if isinstance(e, psycopg2.Error) else str(e), "danger")
    return redirect(request.referrer or url_for("assets"))


# ---------------------------------------------------------------------------
# Watchlist  (insert / delete)
# ---------------------------------------------------------------------------
@app.get("/watchlist")
def watchlist():
    me = current_user()
    rows = query("""
        SELECT w.watchlist_id, w.added_at, a.asset_id, a.ticker, a.asset_name, a.sector, a.asset_type,
               a.current_price,
               (SELECT STRING_AGG(p.portfolio_name, ', ' ORDER BY p.portfolio_name)
                  FROM holdings h JOIN portfolios p ON p.portfolio_id = h.portfolio_id
                 WHERE p.user_id = w.user_id AND h.asset_id = w.asset_id) AS held_in
        FROM watchlist w
        JOIN assets a ON a.asset_id = w.asset_id
        WHERE w.user_id = %s
        ORDER BY w.added_at DESC""", (me["user_id"],)) if me else []
    available = query("""SELECT asset_id, ticker, asset_name FROM assets
                         WHERE asset_id NOT IN (SELECT asset_id FROM watchlist WHERE user_id = %s)
                         ORDER BY ticker""", (me["user_id"],)) if me else []
    return render_template("watchlist.html", rows=rows, available=available)


@app.post("/watchlist")
def add_watch():
    me = current_user()
    try:
        with tx() as cur:
            cur.execute("""INSERT INTO watchlist (user_id, asset_id) VALUES (%s, %s)
                           RETURNING (SELECT ticker FROM assets WHERE asset_id = %s)""",
                        (me["user_id"], int(request.form["asset_id"]), int(request.form["asset_id"])))
            t = cur.fetchone()["ticker"]
        flash(f"{t} added to your watchlist.", "success")
    except (ValueError, KeyError, psycopg2.Error) as e:
        flash(db_error_message(e) if isinstance(e, psycopg2.Error) else "Choose an asset.", "danger")
    return redirect(request.referrer or url_for("watchlist"))


@app.post("/watchlist/<int:watchlist_id>/delete")
def delete_watch(watchlist_id):
    with tx() as cur:
        cur.execute("""DELETE FROM watchlist w USING assets a
                       WHERE w.watchlist_id = %s AND a.asset_id = w.asset_id RETURNING a.ticker""", (watchlist_id,))
        row = cur.fetchone()
    if row:
        flash(f"{row['ticker']} removed from your watchlist.", "warning")
    return redirect(request.referrer or url_for("watchlist"))


# ---------------------------------------------------------------------------
# Target allocations  (update — all-or-nothing in one transaction)
# ---------------------------------------------------------------------------
@app.route("/portfolios/<int:portfolio_id>/allocations", methods=["GET", "POST"])
def edit_allocations(portfolio_id):
    p = get_portfolio(portfolio_id)
    if request.method == "POST":
        f = request.form
        try:
            with tx() as cur:
                # Existing rows: update or delete
                for aid in f.getlist("allocation_id"):
                    if f.get(f"remove_{aid}"):
                        cur.execute("DELETE FROM target_allocations WHERE allocation_id = %s AND portfolio_id = %s",
                                    (int(aid), portfolio_id))
                    else:
                        cur.execute("""UPDATE target_allocations
                                       SET target_percentage = %s, drift_threshold = %s
                                       WHERE allocation_id = %s AND portfolio_id = %s""",
                                    (to_decimal(f[f"target_{aid}"], "Target %", 0),
                                     to_decimal(f[f"threshold_{aid}"], "Threshold", 0, allow_zero=False),
                                     int(aid), portfolio_id))
                # New rows
                for sector, target, thr in zip(f.getlist("new_sector"), f.getlist("new_target"),
                                               f.getlist("new_threshold")):
                    if sector.strip() and target.strip():
                        cur.execute("""INSERT INTO target_allocations
                                       (portfolio_id, sector, target_percentage, drift_threshold)
                                       VALUES (%s, %s, %s, %s)""",
                                    (portfolio_id, sector.strip(), to_decimal(target, "Target %", 0),
                                     to_decimal(thr or 5, "Threshold", 0, allow_zero=False)))
                # Business rule checked inside the same transaction: targets must total 100%
                cur.execute("""SELECT COALESCE(SUM(target_percentage), 0) AS total, COUNT(*) AS n
                               FROM target_allocations WHERE portfolio_id = %s""", (portfolio_id,))
                chk = cur.fetchone()
                if chk["n"] > 0 and abs(chk["total"] - 100) > Decimal("0.01"):
                    raise ValueError(f"Targets must add up to 100% (they add up to {chk['total']}%). Nothing was saved.")
            flash("Target allocation saved.", "success")
            return redirect(url_for("drift", portfolio_id=portfolio_id))
        except (ValueError, psycopg2.Error) as e:
            flash(db_error_message(e) if isinstance(e, psycopg2.Error) else str(e), "danger")
    rows = query("""SELECT t.*, COALESCE(s.actual_pct, 0) AS actual_pct
                    FROM target_allocations t
                    LEFT JOIN v_sector_allocation s ON s.portfolio_id = t.portfolio_id AND s.sector = t.sector
                    WHERE t.portfolio_id = %s ORDER BY t.target_percentage DESC, t.sector""", (portfolio_id,))
    sectors = [r["sector"] for r in query("SELECT DISTINCT sector FROM assets ORDER BY sector")]
    untargeted = query("""SELECT sector, actual_pct FROM v_sector_allocation
                          WHERE portfolio_id = %s AND NOT has_target ORDER BY actual_pct DESC""", (portfolio_id,))
    return render_template("edit_allocations.html", p=p, rows=rows, sectors=sectors, untargeted=untargeted)


# ---------------------------------------------------------------------------
# ADVANCED FUNCTION: Portfolio Drift Detection & Rebalancing Advisor
# ---------------------------------------------------------------------------
DRIFT_SQL = """
SELECT sector, has_target, actual_value, total_value, actual_pct, target_pct,
       threshold, drift_pct, target_value, rebalance_amount, status
FROM v_sector_allocation
WHERE portfolio_id = %s
ORDER BY ABS(drift_pct) DESC, sector
"""

# Candidate instruments for each sector the advisor may trade, ranked:
#   1 = already held in this portfolio, 2 = on the owner's watchlist,
#   3 = a fund (ETF / bond fund) covering the sector, 4 = any other asset.
CANDIDATES_SQL = """
SELECT a.asset_id, a.ticker, a.asset_name, a.sector, a.asset_type, a.current_price,
       h.quantity, h.avg_cost_basis,
       ROUND(h.quantity * a.current_price, 2)                     AS market_value,
       ROUND(h.quantity * (a.current_price - h.avg_cost_basis), 2) AS unrealized_gain,
       ROUND(100 * (a.current_price - h.avg_cost_basis) / NULLIF(h.avg_cost_basis, 0), 2) AS gain_pct,
       CASE WHEN h.holding_id IS NOT NULL THEN 1
            WHEN w.watchlist_id IS NOT NULL THEN 2
            WHEN a.asset_type IN ('ETF', 'bond') THEN 3
            ELSE 4 END AS source_rank,
       ROW_NUMBER() OVER (
           PARTITION BY a.sector
           ORDER BY CASE WHEN h.holding_id IS NOT NULL THEN 1
                         WHEN w.watchlist_id IS NOT NULL THEN 2
                         WHEN a.asset_type IN ('ETF', 'bond') THEN 3 ELSE 4 END,
                    h.quantity * a.current_price DESC NULLS LAST, a.ticker) AS rank_in_sector
FROM assets a
JOIN portfolios p ON p.portfolio_id = %(pid)s
LEFT JOIN holdings  h ON h.asset_id = a.asset_id AND h.portfolio_id = p.portfolio_id
LEFT JOIN watchlist w ON w.asset_id = a.asset_id AND w.user_id = p.user_id
WHERE a.sector = ANY(%(sectors)s) AND a.current_price > 0
ORDER BY a.sector, rank_in_sector
"""


def _units(asset, dollars, rounding):
    """Dollar amount -> tradeable units. Crypto trades fractionally (4 dp); stocks,
    ETFs and bond funds trade in whole shares (rounded to nearest, or floored)."""
    price = float(asset["current_price"])
    raw = dollars / price
    if asset["asset_type"] == "crypto":
        return math.floor(raw * 10000) / 10000
    return math.floor(raw) if rounding == "floor" else round(raw)


def plan_sector_targets(rows, total, mode, cash):
    """Decide how many dollars to move into (+) or out of (-) each sector.

    mode = 'full'      : rebalance every sector exactly to target (self-financing).
    mode = 'threshold' : only touch sectors outside their drift band; sells and buys
                         are scaled so the plan is cash-neutral.
    mode = 'cash'      : invest new cash only (no sells, no capital-gains tax):
                         cash goes to the sectors with the largest shortfall
                         relative to the post-contribution target.
    """
    plan = {r["sector"]: 0.0 for r in rows}
    notes = []
    if mode == "cash":
        new_total = total + cash
        shortfall = {r["sector"]: max(0.0, new_total * float(r["target_pct"]) / 100 - float(r["actual_value"]))
                     for r in rows}
        need = sum(shortfall.values())
        if need <= 0:
            notes.append("Nothing is below target; the cash is split by target weight.")
            weights = {r["sector"]: float(r["target_pct"]) for r in rows}
            wsum = sum(weights.values()) or 1
            for s in plan:
                plan[s] = cash * weights[s] / wsum
        elif cash <= need:
            for s in plan:
                plan[s] = cash * shortfall[s] / need
            notes.append(f"Shortfalls total {money(need)}; the {money(cash)} contribution is split in proportion "
                         f"to each sector's shortfall. Contributing {money(need)} would close every gap without selling.")
        else:
            for s in plan:
                plan[s] = shortfall[s]
            extra = cash - need
            wsum = sum(float(r["target_pct"]) for r in rows) or 1
            for r in rows:
                plan[r["sector"]] += extra * float(r["target_pct"]) / wsum
            notes.append(f"The contribution covers every shortfall ({money(need)}); the remaining "
                         f"{money(extra)} is split by target weight.")
        return plan, notes

    for r in rows:
        if mode == "full" or r["status"] != "ON TARGET":
            plan[r["sector"]] = float(r["rebalance_amount"])
    if mode == "threshold":
        buys = sum(v for v in plan.values() if v > 0)
        sells = -sum(v for v in plan.values() if v < 0)
        if buys and sells and abs(buys - sells) > 0.01:
            if buys > sells:
                for s, v in plan.items():
                    if v > 0:
                        plan[s] = v * sells / buys
                notes.append(f"Only out-of-band sectors are traded. Buys were scaled down so they are funded by "
                             f"the {money(sells)} of sells (no new cash needed).")
            else:
                for s, v in plan.items():
                    if v < 0:
                        plan[s] = v * buys / sells
                notes.append(f"Only out-of-band sectors are traded. Sells were scaled down to the {money(buys)} "
                             f"needed for buys, so no idle cash is left over.")
        elif buys and not sells:
            notes.append("Flagged sectors are only underweight; no out-of-band sector can fund them. "
                         "Try 'invest new cash' mode.")
            plan = {s: 0.0 for s in plan}
        elif sells and not buys:
            notes.append("Flagged sectors are only overweight; proceeds are sent to in-band underweight sectors.")
            under = {r["sector"]: float(r["rebalance_amount"]) for r in rows if float(r["rebalance_amount"]) > 0}
            usum = sum(under.values()) or 1
            for s, v in under.items():
                plan[s] = sells * v / usum
    return plan, notes


def build_trades(plan, candidates, mode):
    """Turn sector dollar amounts into concrete trades.

    SELLS are tax-aware: within a sector, positions are sold in order of lowest
    unrealized gain % first (losses first = tax-loss harvesting, then the smallest
    gains), so the plan realizes as little taxable gain as possible.
    BUYS go to existing positions in the sector (split by current weight); if none
    are held, to the owner's watchlist ideas in that sector; else to a sector fund.
    """
    by_sector = {}
    for c in candidates:
        by_sector.setdefault(c["sector"], []).append(c)
    trades, unfilled = [], []

    for sector, amount in plan.items():
        if abs(amount) < 1:
            continue
        cands = by_sector.get(sector, [])
        if amount < 0:  # ---- SELL ----
            remaining = -amount
            held = sorted([c for c in cands if c["quantity"]],
                          key=lambda c: (float(c["gain_pct"] or 0), -float(c["market_value"])))
            for c in held:
                if remaining < float(c["current_price"]) / 2 and c["asset_type"] != "crypto":
                    break
                units = min(float(c["quantity"]), _units(c, remaining, "round"))
                if units <= 0:
                    continue
                value = units * float(c["current_price"])
                gain = units * (float(c["current_price"]) - float(c["avg_cost_basis"]))
                trades.append({"action": "SELL", "sector": sector, "ticker": c["ticker"],
                               "asset_name": c["asset_name"], "asset_id": c["asset_id"],
                               "asset_type": c["asset_type"], "units": units, "price": float(c["current_price"]),
                               "value": value, "realized_gain": gain, "gain_pct": c["gain_pct"],
                               "why": "loss — harvest" if gain < 0 else "lowest gain first"})
                remaining -= value
                if remaining <= 0.5:
                    break
        else:  # ---- BUY ----
            held = [c for c in cands if c["source_rank"] == 1]
            if held:
                targets = held
                weights = [float(c["market_value"]) for c in held]
                why = "add to existing position"
            else:
                watched = [c for c in cands if c["source_rank"] == 2][:2]
                if watched:
                    targets, weights, why = watched, [1.0] * len(watched), "from your watchlist"
                else:
                    fund = [c for c in cands if c["source_rank"] == 3][:1] or cands[:1]
                    targets, weights, why = fund, [1.0], ("sector fund" if fund and fund[0]["source_rank"] == 3
                                                         else "sector representative")
            if not targets:
                unfilled.append(sector)
                continue
            wsum = sum(weights) or 1
            for c, w in zip(targets, weights):
                dollars = amount * w / wsum
                # in cash mode never spend more than allotted -> floor
                units = _units(c, dollars, "floor" if mode == "cash" else "round")
                if units <= 0:
                    continue
                trades.append({"action": "BUY", "sector": sector, "ticker": c["ticker"],
                               "asset_name": c["asset_name"], "asset_id": c["asset_id"],
                               "asset_type": c["asset_type"], "units": units, "price": float(c["current_price"]),
                               "value": units * float(c["current_price"]), "realized_gain": 0.0,
                               "gain_pct": None, "why": why})
    trades.sort(key=lambda t: (t["action"] != "SELL", -t["value"]))
    return trades, unfilled


@app.get("/drift")
def drift():
    pid = request.args.get("portfolio_id", type=int)
    p = get_portfolio(pid) if pid else None
    me = current_user()
    overview = query("""
        SELECT p.portfolio_id, p.portfolio_name, p.account_type,
               COALESCE(MAX(s.total_value), 0)                          AS total_value,
               COUNT(*) FILTER (WHERE s.status <> 'ON TARGET')           AS flagged,
               COALESCE(MAX(ABS(s.drift_pct)), 0)                        AS max_drift,
               ROUND(COALESCE(SUM(ABS(s.drift_pct)), 0) / 2, 2)          AS drift_score,
               BOOL_OR(s.has_target)                                     AS has_targets
        FROM portfolios p
        LEFT JOIN v_sector_allocation s ON s.portfolio_id = p.portfolio_id
        WHERE p.user_id = %s
        GROUP BY p.portfolio_id ORDER BY drift_score DESC""", (me["user_id"],)) if me else []

    if not p:
        return render_template("drift.html", overview=overview, p=None)

    mode = request.args.get("mode", "full")
    if mode not in ("full", "threshold", "cash"):
        mode = "full"
    try:
        cash = max(0.0, float(request.args.get("cash") or 0))
    except ValueError:
        cash = 0.0
    if mode == "cash" and cash <= 0:
        cash = 5000.0

    rows = query(DRIFT_SQL, (pid,))
    has_targets = any(r["has_target"] for r in rows)
    total = float(rows[0]["total_value"]) if rows and rows[0]["total_value"] else 0.0

    trades, unfilled, notes, after = [], [], [], []
    plan = {}
    if rows and has_targets and (total > 0 or mode == "cash"):
        plan, notes = plan_sector_targets(rows, total, mode, cash)
        candidates = query(CANDIDATES_SQL, {"pid": pid, "sectors": [s for s, v in plan.items() if abs(v) >= 1]})
        trades, unfilled = build_trades(plan, candidates, mode)

        # Projected allocation after executing the trades (with share rounding)
        delta = {}
        for t in trades:
            delta[t["sector"]] = delta.get(t["sector"], 0) + (t["value"] if t["action"] == "BUY" else -t["value"])
        new_total = total + sum(delta.values())
        for r in rows:
            new_val = float(r["actual_value"]) + delta.get(r["sector"], 0)
            new_pct = 100 * new_val / new_total if new_total else 0
            new_drift = new_pct - float(r["target_pct"])
            after.append({"sector": r["sector"], "pct": new_pct, "drift": new_drift,
                          "ok": abs(new_drift) <= float(r["threshold"])})

    stats = {
        "total": total,
        "flagged": sum(1 for r in rows if r["status"] != "ON TARGET"),
        "drift_score": sum(abs(float(r["drift_pct"])) for r in rows) / 2,
        "buys": sum(t["value"] for t in trades if t["action"] == "BUY"),
        "sells": sum(t["value"] for t in trades if t["action"] == "SELL"),
        "realized": sum(t["realized_gain"] for t in trades),
        "after_score": sum(abs(a["drift"]) for a in after) / 2 if after else None,
    }
    stats["net_cash"] = stats["sells"] - stats["buys"]
    return render_template("drift.html", overview=overview, p=p, rows=rows, has_targets=has_targets,
                           mode=mode, cash=cash, trades=trades, unfilled=unfilled, notes=notes,
                           plan=plan, after={a["sector"]: a for a in after}, stats=stats,
                           drift_sql=DRIFT_SQL.strip(), candidates_sql=CANDIDATES_SQL.strip())


@app.post("/drift/<int:portfolio_id>/execute")
def execute_rebalance(portfolio_id):
    """Record the suggested trades as real transactions in ONE database transaction.
    If any trade fails (e.g. an oversell), the whole rebalance is rolled back."""
    get_portfolio(portfolio_id)
    f = request.form
    try:
        with tx() as cur:
            n = 0
            for action, asset_id, units, price in zip(f.getlist("action"), f.getlist("asset_id"),
                                                       f.getlist("units"), f.getlist("price")):
                cur.execute("""INSERT INTO transactions
                               (portfolio_id, asset_id, transaction_type, quantity, price_per_unit, transaction_date)
                               VALUES (%s, %s, %s, %s, %s, CURRENT_DATE)""",
                            (portfolio_id, int(asset_id), action.lower(), Decimal(units), Decimal(price)))
                n += 1
        flash(f"Rebalance executed: {n} trades recorded atomically. Drift re-computed below.", "success")
    except (ValueError, psycopg2.Error) as e:
        flash("Rebalance rolled back: " + (db_error_message(e) if isinstance(e, psycopg2.Error) else str(e)), "danger")
    return redirect(url_for("drift", portfolio_id=portfolio_id))


# ---------------------------------------------------------------------------
# Showcase of interesting queries (demo item 3)
# ---------------------------------------------------------------------------
SHOWCASE = [
    ("Top 10 positions by unrealized gain across all users",
     "4-table join (Users ⋈ Portfolios ⋈ Holdings ⋈ Assets) with computed columns.",
     """SELECT u.username, p.portfolio_name, a.ticker, a.sector,
       h.quantity, h.avg_cost_basis, a.current_price,
       ROUND(h.quantity * (a.current_price - h.avg_cost_basis), 2) AS unrealized_gain,
       ROUND(100 * (a.current_price - h.avg_cost_basis) / h.avg_cost_basis, 1) AS gain_pct
FROM users u
JOIN portfolios p ON p.user_id = u.user_id
JOIN holdings   h ON h.portfolio_id = p.portfolio_id
JOIN assets     a ON a.asset_id = h.asset_id
ORDER BY unrealized_gain DESC
LIMIT 10"""),
    ("Net worth leaderboard: invested capital vs. current value per user",
     "CTEs + LEFT JOINs + conditional aggregation (FILTER) + RANK() window function.",
     """WITH flows AS (
    SELECT p.user_id,
           SUM(t.quantity * t.price_per_unit) FILTER (WHERE t.transaction_type = 'buy')      AS bought,
           SUM(t.quantity * t.price_per_unit) FILTER (WHERE t.transaction_type = 'sell')     AS sold,
           SUM(t.quantity * t.price_per_unit) FILTER (WHERE t.transaction_type = 'dividend') AS dividends
    FROM transactions t JOIN portfolios p ON p.portfolio_id = t.portfolio_id
    GROUP BY p.user_id
), worth AS (
    SELECT p.user_id, SUM(hv.market_value) AS market_value
    FROM v_holding_values hv JOIN portfolios p ON p.portfolio_id = hv.portfolio_id
    GROUP BY p.user_id
)
SELECT RANK() OVER (ORDER BY w.market_value DESC) AS rank, u.username,
       ROUND(f.bought - COALESCE(f.sold, 0), 2)   AS net_invested,
       ROUND(w.market_value, 2)                   AS market_value,
       ROUND(COALESCE(f.dividends, 0), 2)         AS dividends,
       ROUND(100 * (w.market_value + COALESCE(f.sold, 0) + COALESCE(f.dividends, 0) - f.bought)
             / f.bought, 1)                       AS total_return_pct
FROM users u
LEFT JOIN flows f ON f.user_id = u.user_id
LEFT JOIN worth w ON w.user_id = u.user_id
ORDER BY rank"""),
    ("Dividend income by user and year",
     "CTE with a 3-table join + GROUP BY on an extracted date part, then a running-total window function.",
     """WITH yearly AS (
    SELECT u.username,
           EXTRACT(YEAR FROM t.transaction_date)::int AS year,
           COUNT(*)                                   AS payments,
           SUM(t.quantity * t.price_per_unit)         AS income
    FROM transactions t
    JOIN portfolios p ON p.portfolio_id = t.portfolio_id
    JOIN users u      ON u.user_id = p.user_id
    WHERE t.transaction_type = 'dividend'
    GROUP BY u.username, year
)
SELECT username, year, payments, ROUND(income, 2) AS income,
       ROUND(SUM(income) OVER (PARTITION BY username ORDER BY year), 2) AS cumulative
FROM yearly
ORDER BY username, year"""),
    ("Platform-wide sector exposure",
     "Aggregation over a view, percentage of total via SUM() OVER ().",
     """SELECT sector,
       COUNT(DISTINCT portfolio_id) AS portfolios,
       COUNT(*)                     AS positions,
       ROUND(SUM(market_value), 2)  AS market_value,
       ROUND(100 * SUM(market_value) / SUM(SUM(market_value)) OVER (), 2) AS pct_of_platform
FROM v_holding_values
GROUP BY sector
ORDER BY market_value DESC"""),
    ("Most-watched assets and how many watchers already own them",
     "LEFT JOIN + correlated EXISTS subquery inside an aggregate.",
     """SELECT a.ticker, a.asset_name, a.sector,
       COUNT(w.watchlist_id) AS watchers,
       COUNT(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM holdings h JOIN portfolios p ON p.portfolio_id = h.portfolio_id
           WHERE p.user_id = w.user_id AND h.asset_id = a.asset_id)) AS watchers_who_own_it
FROM assets a
JOIN watchlist w ON w.asset_id = a.asset_id
GROUP BY a.asset_id
HAVING COUNT(w.watchlist_id) >= 2
ORDER BY watchers DESC, a.ticker"""),
    ("Assets nobody holds or watches",
     "Anti-join with NOT EXISTS on two tables.",
     """SELECT a.ticker, a.asset_name, a.sector, a.asset_type, a.current_price
FROM assets a
WHERE NOT EXISTS (SELECT 1 FROM holdings  h WHERE h.asset_id = a.asset_id)
  AND NOT EXISTS (SELECT 1 FROM watchlist w WHERE w.asset_id = a.asset_id)
ORDER BY a.sector, a.ticker"""),
    ("Portfolios most in need of rebalancing",
     "Aggregation over the drift view; drift score = Σ|drift| / 2 (the % of the portfolio that must move).",
     """SELECT u.username, p.portfolio_name, p.account_type,
       ROUND(MAX(s.total_value), 2)                          AS total_value,
       COUNT(*) FILTER (WHERE s.status <> 'ON TARGET')       AS sectors_flagged,
       ROUND(SUM(ABS(s.drift_pct)) / 2, 2)                   AS drift_score
FROM v_sector_allocation s
JOIN portfolios p ON p.portfolio_id = s.portfolio_id
JOIN users u      ON u.user_id = p.user_id
GROUP BY u.username, p.portfolio_id
ORDER BY drift_score DESC"""),
]


@app.get("/queries")
def queries():
    results = []
    for title, desc, sql in SHOWCASE:
        conn = get_conn()
        with conn.cursor() as cur:
            cur.execute(sql)
            cols = [d.name for d in cur.description]
            rows = cur.fetchall()
        conn.commit()
        results.append({"title": title, "desc": desc, "sql": sql, "cols": cols, "rows": rows})
    return render_template("queries.html", results=results)


@app.errorhandler(404)
def not_found(e):
    return render_template("base.html", not_found=True), 404


if __name__ == "__main__":
    app.run(debug=True)
