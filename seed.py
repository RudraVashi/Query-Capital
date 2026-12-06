"""
QueryCapital — seed.py

Resets the database (runs schema.sql) and fills it with realistic sample data:
  * 8 users, 2-3 portfolios each (brokerage / retirement / crypto)
  * 95 real assets (stocks, ETFs, bond funds, crypto) with static snapshot prices
  * ~450 transactions: lump-sum buys, dollar-cost averaging every 4 months,
    partial/full sells, and dividend payments
  * holdings (built automatically by the database trigger from the transactions)
  * target sector allocations per portfolio
  * watchlist entries

Usage:
    python seed.py                       # uses $DATABASE_URL or "dbname=querycapital"
    DATABASE_URL=postgresql://user:pw@localhost/querycapital python seed.py

The generator is seeded, so every run produces the same data.
"""

import math
import os
import random
from datetime import date, timedelta
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values
from werkzeug.security import generate_password_hash

DSN = os.environ.get("DATABASE_URL", "dbname=querycapital")
HERE = Path(__file__).resolve().parent
TODAY = date(2026, 11, 30)          # "as of" date for the static price snapshot
rng = random.Random(3443)

# ---------------------------------------------------------------------------
# Assets: (ticker, name, sector, type, snapshot price, annual dividend yield)
# Prices are an approximate static snapshot; they are only used for valuation.
# ---------------------------------------------------------------------------
ASSETS = [
    # Technology
    ("AAPL", "Apple Inc.", "Technology", "stock", 236.40, 0.004),
    ("MSFT", "Microsoft Corporation", "Technology", "stock", 478.20, 0.007),
    ("NVDA", "NVIDIA Corporation", "Technology", "stock", 181.50, 0.0002),
    ("AVGO", "Broadcom Inc.", "Technology", "stock", 342.10, 0.007),
    ("ORCL", "Oracle Corporation", "Technology", "stock", 218.75, 0.009),
    ("CRM", "Salesforce, Inc.", "Technology", "stock", 258.30, 0.006),
    ("ADBE", "Adobe Inc.", "Technology", "stock", 379.90, 0.0),
    ("AMD", "Advanced Micro Devices, Inc.", "Technology", "stock", 212.40, 0.0),
    ("INTC", "Intel Corporation", "Technology", "stock", 35.20, 0.0),
    ("CSCO", "Cisco Systems, Inc.", "Technology", "stock", 68.15, 0.024),
    ("QCOM", "QUALCOMM Incorporated", "Technology", "stock", 164.80, 0.021),
    ("TXN", "Texas Instruments Incorporated", "Technology", "stock", 189.60, 0.029),
    ("IBM", "International Business Machines", "Technology", "stock", 281.30, 0.024),
    ("NOW", "ServiceNow, Inc.", "Technology", "stock", 852.00, 0.0),
    ("XLK", "Technology Select Sector SPDR Fund", "Technology", "ETF", 281.90, 0.006),
    # Communication Services
    ("GOOGL", "Alphabet Inc. Class A", "Communication Services", "stock", 291.40, 0.003),
    ("META", "Meta Platforms, Inc.", "Communication Services", "stock", 688.20, 0.003),
    ("NFLX", "Netflix, Inc.", "Communication Services", "stock", 109.80, 0.0),
    ("DIS", "The Walt Disney Company", "Communication Services", "stock", 114.60, 0.009),
    ("VZ", "Verizon Communications Inc.", "Communication Services", "stock", 41.30, 0.065),
    ("T", "AT&T Inc.", "Communication Services", "stock", 26.90, 0.041),
    ("XLC", "Communication Services Select Sector SPDR Fund", "Communication Services", "ETF", 112.40, 0.009),
    # Consumer Discretionary
    ("AMZN", "Amazon.com, Inc.", "Consumer Discretionary", "stock", 229.70, 0.0),
    ("TSLA", "Tesla, Inc.", "Consumer Discretionary", "stock", 418.60, 0.0),
    ("HD", "The Home Depot, Inc.", "Consumer Discretionary", "stock", 381.20, 0.024),
    ("MCD", "McDonald's Corporation", "Consumer Discretionary", "stock", 304.50, 0.024),
    ("NKE", "NIKE, Inc.", "Consumer Discretionary", "stock", 69.80, 0.022),
    ("SBUX", "Starbucks Corporation", "Consumer Discretionary", "stock", 87.90, 0.028),
    ("LOW", "Lowe's Companies, Inc.", "Consumer Discretionary", "stock", 244.30, 0.019),
    ("XLY", "Consumer Discretionary Select Sector SPDR Fund", "Consumer Discretionary", "ETF", 236.10, 0.008),
    # Healthcare
    ("UNH", "UnitedHealth Group Incorporated", "Healthcare", "stock", 331.40, 0.026),
    ("JNJ", "Johnson & Johnson", "Healthcare", "stock", 204.80, 0.025),
    ("LLY", "Eli Lilly and Company", "Healthcare", "stock", 1012.50, 0.006),
    ("PFE", "Pfizer Inc.", "Healthcare", "stock", 25.70, 0.068),
    ("ABBV", "AbbVie Inc.", "Healthcare", "stock", 226.30, 0.029),
    ("MRK", "Merck & Co., Inc.", "Healthcare", "stock", 99.60, 0.033),
    ("TMO", "Thermo Fisher Scientific Inc.", "Healthcare", "stock", 561.20, 0.003),
    ("XLV", "Health Care Select Sector SPDR Fund", "Healthcare", "ETF", 149.80, 0.016),
    # Financials
    ("JPM", "JPMorgan Chase & Co.", "Financials", "stock", 309.70, 0.019),
    ("BAC", "Bank of America Corporation", "Financials", "stock", 52.40, 0.021),
    ("V", "Visa Inc.", "Financials", "stock", 338.90, 0.007),
    ("MA", "Mastercard Incorporated", "Financials", "stock", 561.80, 0.005),
    ("GS", "The Goldman Sachs Group, Inc.", "Financials", "stock", 818.40, 0.016),
    ("BRK.B", "Berkshire Hathaway Inc. Class B", "Financials", "stock", 502.10, 0.0),
    ("MS", "Morgan Stanley", "Financials", "stock", 164.90, 0.024),
    ("XLF", "Financial Select Sector SPDR Fund", "Financials", "ETF", 54.20, 0.014),
    # Consumer Staples
    ("PG", "The Procter & Gamble Company", "Consumer Staples", "stock", 149.70, 0.027),
    ("KO", "The Coca-Cola Company", "Consumer Staples", "stock", 70.30, 0.029),
    ("PEP", "PepsiCo, Inc.", "Consumer Staples", "stock", 145.20, 0.038),
    ("WMT", "Walmart Inc.", "Consumer Staples", "stock", 104.60, 0.009),
    ("COST", "Costco Wholesale Corporation", "Consumer Staples", "stock", 901.30, 0.005),
    ("XLP", "Consumer Staples Select Sector SPDR Fund", "Consumer Staples", "ETF", 78.90, 0.026),
    # Energy
    ("XOM", "Exxon Mobil Corporation", "Energy", "stock", 115.40, 0.034),
    ("CVX", "Chevron Corporation", "Energy", "stock", 154.70, 0.044),
    ("COP", "ConocoPhillips", "Energy", "stock", 91.80, 0.034),
    ("XLE", "Energy Select Sector SPDR Fund", "Energy", "ETF", 89.60, 0.033),
    # Industrials
    ("CAT", "Caterpillar Inc.", "Industrials", "stock", 589.30, 0.010),
    ("BA", "The Boeing Company", "Industrials", "stock", 209.80, 0.0),
    ("HON", "Honeywell International Inc.", "Industrials", "stock", 199.40, 0.023),
    ("UPS", "United Parcel Service, Inc.", "Industrials", "stock", 97.60, 0.067),
    ("GE", "GE Aerospace", "Industrials", "stock", 301.20, 0.005),
    ("XLI", "Industrial Select Sector SPDR Fund", "Industrials", "ETF", 154.90, 0.014),
    # Utilities
    ("NEE", "NextEra Energy, Inc.", "Utilities", "stock", 85.10, 0.028),
    ("DUK", "Duke Energy Corporation", "Utilities", "stock", 120.30, 0.035),
    ("SO", "The Southern Company", "Utilities", "stock", 90.20, 0.032),
    ("XLU", "Utilities Select Sector SPDR Fund", "Utilities", "ETF", 85.40, 0.028),
    # Real Estate
    ("O", "Realty Income Corporation", "Real Estate", "stock", 57.30, 0.056),
    ("AMT", "American Tower Corporation", "Real Estate", "stock", 180.20, 0.037),
    ("PLD", "Prologis, Inc.", "Real Estate", "stock", 124.60, 0.032),
    ("VNQ", "Vanguard Real Estate ETF", "Real Estate", "ETF", 91.70, 0.038),
    # Materials
    ("LIN", "Linde plc", "Materials", "stock", 429.50, 0.013),
    ("XLB", "Materials Select Sector SPDR Fund", "Materials", "ETF", 89.80, 0.019),
    # Broad Market
    ("VOO", "Vanguard S&P 500 ETF", "Broad Market", "ETF", 628.40, 0.012),
    ("VTI", "Vanguard Total Stock Market ETF", "Broad Market", "ETF", 334.70, 0.013),
    ("SPY", "SPDR S&P 500 ETF Trust", "Broad Market", "ETF", 683.90, 0.012),
    ("QQQ", "Invesco QQQ Trust", "Broad Market", "ETF", 619.80, 0.005),
    ("SCHD", "Schwab U.S. Dividend Equity ETF", "Broad Market", "ETF", 27.60, 0.037),
    ("VXUS", "Vanguard Total International Stock ETF", "Broad Market", "ETF", 73.90, 0.030),
    # Fixed Income
    ("BND", "Vanguard Total Bond Market ETF", "Fixed Income", "bond", 74.20, 0.037),
    ("AGG", "iShares Core U.S. Aggregate Bond ETF", "Fixed Income", "bond", 100.40, 0.038),
    ("TLT", "iShares 20+ Year Treasury Bond ETF", "Fixed Income", "bond", 89.30, 0.043),
    ("SHY", "iShares 1-3 Year Treasury Bond ETF", "Fixed Income", "bond", 82.90, 0.040),
    ("TIP", "iShares TIPS Bond ETF", "Fixed Income", "bond", 110.80, 0.030),
    # Crypto (sub-sectors so crypto portfolios can have meaningful targets)
    ("BTC", "Bitcoin", "Crypto: Store of Value", "crypto", 91850.00, 0.0),
    ("LTC", "Litecoin", "Crypto: Store of Value", "crypto", 84.60, 0.0),
    ("ETH", "Ethereum", "Crypto: Smart Contracts", "crypto", 3085.00, 0.0),
    ("SOL", "Solana", "Crypto: Smart Contracts", "crypto", 139.40, 0.0),
    ("ADA", "Cardano", "Crypto: Smart Contracts", "crypto", 0.45, 0.0),
    ("AVAX", "Avalanche", "Crypto: Smart Contracts", "crypto", 14.20, 0.0),
    ("DOT", "Polkadot", "Crypto: Smart Contracts", "crypto", 2.60, 0.0),
    ("LINK", "Chainlink", "Crypto: DeFi", "crypto", 13.90, 0.0),
    ("UNI", "Uniswap", "Crypto: DeFi", "crypto", 6.10, 0.0),
    ("AAVE", "Aave", "Crypto: DeFi", "crypto", 188.70, 0.0),
    ("XRP", "XRP", "Crypto: Payments", "crypto", 2.08, 0.0),
    ("XLM", "Stellar", "Crypto: Payments", "crypto", 0.25, 0.0),
]

# Expected annual return used to back-calculate historical prices, and noise.
SECTOR_GROWTH = {
    "Technology": (0.22, 0.10), "Communication Services": (0.18, 0.09),
    "Consumer Discretionary": (0.12, 0.10), "Healthcare": (0.03, 0.07),
    "Financials": (0.16, 0.07), "Consumer Staples": (0.05, 0.04),
    "Energy": (0.02, 0.07), "Industrials": (0.14, 0.07), "Utilities": (0.09, 0.05),
    "Real Estate": (0.03, 0.06), "Materials": (0.05, 0.06),
    "Broad Market": (0.14, 0.05), "Fixed Income": (0.00, 0.02),
}
CRYPTO_GROWTH = (0.45, 0.22)

# ---------------------------------------------------------------------------
# Investment strategies -> target sector weights and preferred instruments
# ---------------------------------------------------------------------------
STRATEGIES = {
    "tech_growth": {
        "targets": {"Technology": 40, "Communication Services": 15,
                    "Consumer Discretionary": 15, "Healthcare": 10,
                    "Financials": 10, "Broad Market": 10},
        "dca": ["QQQ"], "prefer": "stock",
    },
    "dividend": {
        "targets": {"Consumer Staples": 20, "Utilities": 15, "Energy": 15,
                    "Financials": 15, "Real Estate": 15, "Healthcare": 20},
        "dca": ["SCHD"], "prefer": "stock",
    },
    "core_satellite": {
        "targets": {"Broad Market": 50, "Technology": 15, "Healthcare": 10,
                    "Financials": 10, "Industrials": 10, "Energy": 5},
        "dca": ["VTI"], "prefer": "stock",
    },
    "retire_balanced": {
        "targets": {"Broad Market": 45, "Fixed Income": 30, "Healthcare": 10,
                    "Consumer Staples": 10, "Utilities": 5},
        "dca": ["VOO", "BND"], "prefer": "ETF",
    },
    "retire_aggressive": {
        "targets": {"Broad Market": 40, "Technology": 25, "Healthcare": 10,
                    "Industrials": 10, "Fixed Income": 15},
        "dca": ["VTI"], "prefer": "ETF",
    },
    "crypto": {
        "targets": {"Crypto: Store of Value": 50, "Crypto: Smart Contracts": 30,
                    "Crypto: DeFi": 10, "Crypto: Payments": 10},
        "dca": ["BTC", "ETH"], "prefer": "crypto",
    },
}

USERS = [
    # username, email, [(portfolio name, account_type, strategy, starting capital)]
    ("alice_chen", "alice.chen@example.com",
     [("Growth Engine", "brokerage", "tech_growth", 60000),
      ("Roth IRA", "retirement", "retire_aggressive", 35000),
      ("Coinbase Stack", "crypto", "crypto", 12000)]),
    ("marcus_johnson", "marcus.j@example.com",
     [("Dividend Machine", "brokerage", "dividend", 80000),
      ("401(k) Rollover", "retirement", "retire_balanced", 120000)]),
    ("priya_patel", "priya.patel@example.com",
     [("Core + Satellites", "brokerage", "core_satellite", 45000),
      ("Traditional IRA", "retirement", "retire_balanced", 50000),
      ("Crypto Sandbox", "crypto", "crypto", 6000)]),
    ("diego_ramirez", "diego.ramirez@example.com",
     [("Tech Bets", "brokerage", "tech_growth", 25000),
      ("Retirement", "retirement", "retire_aggressive", 40000)]),
    ("emma_wilson", "emma.wilson@example.com",
     [("Income Portfolio", "brokerage", "dividend", 55000),
      ("SEP IRA", "retirement", "retire_balanced", 70000)]),
    ("noah_kim", "noah.kim@example.com",
     [("Long-Term Crypto", "crypto", "crypto", 20000),
      ("Index Core", "brokerage", "core_satellite", 30000)]),
    ("sofia_martinez", "sofia.m@example.com",
     [("Family Brokerage", "brokerage", "core_satellite", 90000),
      ("Roth IRA", "retirement", "retire_aggressive", 28000),
      ("High Yield", "brokerage", "dividend", 40000)]),
    ("liam_obrien", "liam.obrien@example.com",
     [("First Portfolio", "brokerage", "tech_growth", 8000),
      ("Roth IRA", "retirement", "retire_balanced", 15000)]),
]


def asset_rows():
    return {a[0]: {"ticker": a[0], "name": a[1], "sector": a[2], "type": a[3],
                   "price": a[4], "yield": a[5]} for a in ASSETS}


PRICE_CACHE = {}


def price_on(asset, d):
    """Deterministic pseudo-historical price for an asset on a date."""
    key = (asset["ticker"], d.year, d.month)
    if key not in PRICE_CACHE:
        growth, vol = CRYPTO_GROWTH if asset["type"] == "crypto" else SECTOR_GROWTH[asset["sector"]]
        years_ago = (TODAY - d).days / 365.25
        noise = rng.gauss(0, vol)
        PRICE_CACHE[key] = max(asset["price"] * math.exp(-growth * years_ago + noise), 0.01)
    return round(PRICE_CACHE[key], 2)


def units_for(asset, dollars, price):
    if asset["type"] == "crypto":
        return round(dollars / price, 4)
    return max(1, round(dollars / price))


def pick_instruments(assets, sector, prefer, k):
    pool = [a for a in assets.values() if a["sector"] == sector]
    preferred = [a for a in pool if a["type"] == prefer or (prefer == "ETF" and a["type"] in ("ETF", "bond"))]
    pool_sorted = preferred + [a for a in pool if a not in preferred]
    if prefer == "stock":
        pool_sorted = [a for a in pool_sorted if a["type"] == "stock"] or pool_sorted
        rng.shuffle(pool_sorted)
    return pool_sorted[:k]


def month_iter(start, end, step):
    d = date(start.year, start.month, 1)
    while d <= end:
        yield d
        m = d.month - 1 + step
        d = date(d.year + m // 12, m % 12 + 1, 1)


def generate_portfolio_events(assets, strategy_key, capital):
    """Return a chronologically ordered list of valid events for one portfolio."""
    strat = STRATEGIES[strategy_key]
    start = date(2023, 6, 1) + timedelta(days=rng.randint(0, 330))
    events = []

    # 1. Lump-sum initial buys spread over the first ~6 weeks, following targets
    #    (with some noise so the portfolio is never perfectly balanced).
    for sector, weight in strat["targets"].items():
        sector_dollars = capital * weight / 100 * rng.uniform(0.8, 1.2)
        k = 1 if weight <= 10 or strat["prefer"] == "ETF" else 2
        picks = pick_instruments(assets, sector, strat["prefer"], k)
        for a in picks:
            d = start + timedelta(days=rng.randint(0, 40))
            p = price_on(a, d)
            events.append([d, a["ticker"], "buy", units_for(a, sector_dollars / len(picks), p), p])

    # 2. Dollar-cost averaging into the core instrument(s) every 4 months
    #    (rotating between them when there is more than one).
    contribution = capital * rng.uniform(0.04, 0.07)
    for i, m in enumerate(month_iter(start + timedelta(days=60), TODAY - timedelta(days=5), 4)):
        t = strat["dca"][i % len(strat["dca"])]
        a = assets[t]
        d = m + timedelta(days=rng.randint(0, 9))
        p = price_on(a, d)
        events.append([d, t, "buy", units_for(a, contribution, p), p])

    # 3. A few opportunistic buys of something new (creates natural drift).
    for _ in range(rng.randint(1, 3)):
        sector = rng.choice(list(strat["targets"]))
        if rng.random() < 0.35 and strategy_key != "crypto":
            sector = rng.choice(["Technology", "Energy", "Materials", "Consumer Discretionary"])
        a = rng.choice([x for x in assets.values() if x["sector"] == sector])
        d = start + timedelta(days=rng.randint(120, (TODAY - start).days - 10))
        p = price_on(a, d)
        events.append([d, a["ticker"], "buy", units_for(a, capital * rng.uniform(0.03, 0.08), p), p])

    events.sort(key=lambda e: e[0])

    # 4. Sells: trim a few positions later in the timeline.
    held_tickers = sorted({e[1] for e in events})
    for t in rng.sample(held_tickers, k=min(len(held_tickers), rng.randint(2, 4))):
        first_buy = min(e[0] for e in events if e[1] == t)
        if (TODAY - first_buy).days < 120:
            continue
        d = first_buy + timedelta(days=rng.randint(90, (TODAY - first_buy).days - 5))
        events.append([d, t, "sell", rng.uniform(0.2, 0.6) if rng.random() < 0.85 else 1.0, None])

    events.sort(key=lambda e: (e[0], 0 if e[2] == "buy" else 1))

    # 5. Simulate the ledger: convert sell fractions to units, drop invalid rows,
    #    then add quarterly dividends for dividend-paying positions.
    qty = {}
    final = []
    for d, t, kind, q, p in events:
        a = assets[t]
        if kind == "buy":
            qty[t] = qty.get(t, 0) + q
            final.append((d, t, "buy", q, p))
        else:
            held = qty.get(t, 0)
            if held <= 0:
                continue
            if q >= 1.0:
                units = held
            elif a["type"] == "crypto":
                units = round(held * q, 4)
            else:
                units = math.floor(held * q)
            if units <= 0:
                continue
            qty[t] = held - units
            final.append((d, t, "sell", units, price_on(a, d)))

    divs = []
    for t in {e[1] for e in final}:
        a = assets[t]
        if a["yield"] < 0.035:         # only track the meaningful income payers
            continue
        for m in month_iter(max(start + timedelta(days=75), date(2025, 1, 1)), TODAY, 6):  # semi-annual, 2025+
            pay_date = m + timedelta(days=14)
            held = sum(q if k == "buy" else -q for d, tt, k, q, p in final if tt == t and d < pay_date)
            if held > 0:
                per_share = round(price_on(a, pay_date) * a["yield"] / 4, 2)
                if per_share > 0:
                    divs.append((pay_date, t, "dividend", round(held, 4), per_share))
    final.extend(divs)
    final.sort(key=lambda e: (e[0], {"buy": 0, "dividend": 1, "sell": 2}[e[2]]))
    return final


def main():
    assets = asset_rows()
    conn = psycopg2.connect(DSN)
    conn.autocommit = False
    cur = conn.cursor()

    print("Running schema.sql ...")
    cur.execute((HERE / "schema.sql").read_text())

    print(f"Inserting {len(ASSETS)} assets ...")
    execute_values(cur,
                   "INSERT INTO assets (ticker, asset_name, sector, asset_type, current_price) VALUES %s",
                   [(a[0], a[1], a[2], a[3], a[4]) for a in ASSETS])
    cur.execute("SELECT ticker, asset_id FROM assets")
    asset_id = dict(cur.fetchall())

    pw = generate_password_hash("password123")
    n_txn = 0
    for i, (username, email, portfolios) in enumerate(USERS):
        created = TODAY - timedelta(days=900 - i * 37)
        cur.execute("""INSERT INTO users (username, email, password_hash, created_at)
                       VALUES (%s, %s, %s, %s) RETURNING user_id""",
                    (username, email, pw, created))
        uid = cur.fetchone()[0]

        held_sectors = set()
        for name, acct, strategy_key, capital in portfolios:
            events = generate_portfolio_events(assets, strategy_key, capital)
            cur.execute("""INSERT INTO portfolios (user_id, portfolio_name, account_type, created_at)
                           VALUES (%s, %s, %s, %s) RETURNING portfolio_id""",
                        (uid, name, acct, events[0][0]))
            pid = cur.fetchone()[0]

            # Transactions go in chronologically; the trigger builds holdings.
            for d, t, kind, q, p in events:
                cur.execute("""INSERT INTO transactions
                               (portfolio_id, asset_id, transaction_type, quantity, price_per_unit, transaction_date)
                               VALUES (%s, %s, %s, %s, %s, %s)""",
                            (pid, asset_id[t], kind, q, p, d))
            n_txn += len(events)

            targets = STRATEGIES[strategy_key]["targets"]
            held_sectors |= set(targets)
            execute_values(cur,
                           "INSERT INTO target_allocations (portfolio_id, sector, target_percentage, drift_threshold) VALUES %s",
                           [(pid, s, w, rng.choice([3.00, 5.00, 5.00, 7.50])) for s, w in targets.items()])

        # Watchlist: mostly ideas in sectors the user cares about, a few wildcards.
        candidates = [t for t, a in assets.items() if a["sector"] in held_sectors]
        picks = rng.sample(candidates, k=rng.randint(4, 7)) + rng.sample(list(assets), k=2)
        for j, t in enumerate(dict.fromkeys(picks)):
            cur.execute("""INSERT INTO watchlist (user_id, asset_id, added_at)
                           VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""",
                        (uid, asset_id[t], TODAY - timedelta(days=rng.randint(1, 400))))

    conn.commit()

    for table in ("users", "portfolios", "assets", "holdings", "transactions", "watchlist", "target_allocations"):
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        print(f"  {table:<20} {cur.fetchone()[0]:>5} rows")
    cur.close()
    conn.close()
    print("Done. Every sample user's password is: password123")


if __name__ == "__main__":
    main()
