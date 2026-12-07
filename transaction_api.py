"""
Transaction Check API

A small web service that checks payments for suspicious activity.

You send it a transaction. It stores the transaction and replies with
"approved" or "flagged", plus the reasons if it was flagged.

Flagging rules:
    1. LARGE AMOUNT : the amount is R50,000 or more
    2. VELOCITY     : the account made 3 or more transactions within 10 minutes
    3. DUPLICATE    : same account, amount and merchant within the last 10 minutes

Endpoints:
    POST /transactions          check and store one transaction
    GET  /transactions          list transactions  (add ?status=flagged to filter)
    GET  /transactions/<id>     one transaction
    GET  /health                is the service up?

All data is synthetic. Only Python's standard library is used.

Run it with:  python transaction_api.py
Then open another terminal and run:  python send_samples.py
"""

import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

DB_FILE = "transactions.db"
HOST = "127.0.0.1"  # this computer, IPv4 (avoids slow "localhost" lookups on Windows)
PORT = 8000

LARGE_AMOUNT = 50_000.00
WINDOW = timedelta(minutes=10)
VELOCITY_LIMIT = 3


# ---------------------------------------------------------------------------
# DATABASE
# ---------------------------------------------------------------------------
def connect(db_path):
    """Open the database and make sure the table exists."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row  # lets us read columns by name
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS transactions (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id TEXT NOT NULL,
            amount     REAL NOT NULL,
            merchant   TEXT NOT NULL,
            timestamp  TEXT NOT NULL,
            status     TEXT NOT NULL,
            reasons    TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def row_to_dict(row):
    return {
        "id": row["id"],
        "account_id": row["account_id"],
        "amount": row["amount"],
        "merchant": row["merchant"],
        "timestamp": row["timestamp"],
        "status": row["status"],
        "reasons": json.loads(row["reasons"]),
    }


def save_transaction(conn, tx, status, reasons):
    cursor = conn.execute(
        "INSERT INTO transactions (account_id, amount, merchant, timestamp, status, reasons) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (tx["account_id"], tx["amount"], tx["merchant"], tx["timestamp"], status, json.dumps(reasons)),
    )
    conn.commit()
    return cursor.lastrowid


def list_transactions(conn, status=None):
    if status:
        rows = conn.execute("SELECT * FROM transactions WHERE status = ? ORDER BY id", (status,))
    else:
        rows = conn.execute("SELECT * FROM transactions ORDER BY id")
    return [row_to_dict(r) for r in rows.fetchall()]


def get_transaction(conn, tx_id):
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    return row_to_dict(row) if row else None


# ---------------------------------------------------------------------------
# VALIDATION: never trust what arrives over the network
# ---------------------------------------------------------------------------
def parse_timestamp(text):
    """Turn '2026-12-07T10:30:00' (or ending in Z / +02:00) into a UTC datetime."""
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment


def validate_transaction(data):
    """
    Check the incoming JSON. Returns (clean_transaction, errors).
    If errors is not empty, the request must be refused.
    """
    errors = []

    if not isinstance(data, dict):
        return None, ["request body must be a JSON object"]

    account_id = data.get("account_id")
    if not isinstance(account_id, str) or not account_id.strip():
        errors.append("account_id is required and must be non-empty text")

    merchant = data.get("merchant")
    if not isinstance(merchant, str) or not merchant.strip():
        errors.append("merchant is required and must be non-empty text")

    amount = data.get("amount")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)):
        errors.append("amount is required and must be a number")
    elif not math.isfinite(amount) or amount <= 0:
        errors.append("amount must be greater than zero")

    raw_timestamp = data.get("timestamp")
    moment = None
    if raw_timestamp is None:
        moment = datetime.now(timezone.utc).replace(tzinfo=None)
    elif not isinstance(raw_timestamp, str):
        errors.append("timestamp must be text like 2026-12-07T10:30:00")
    else:
        try:
            moment = parse_timestamp(raw_timestamp)
        except ValueError:
            errors.append("timestamp must look like 2026-12-07T10:30:00")

    if errors:
        return None, errors

    return {
        "account_id": account_id.strip(),
        "amount": round(float(amount), 2),
        "merchant": merchant.strip(),
        "timestamp": moment.replace(microsecond=0).isoformat(),
    }, []


# ---------------------------------------------------------------------------
# RULES: deciding approved or flagged
# ---------------------------------------------------------------------------
def evaluate(conn, tx):
    """Apply the three rules. Returns a list of reasons (empty = approved)."""
    reasons = []
    moment = datetime.fromisoformat(tx["timestamp"])
    window_start = (moment - WINDOW).isoformat()

    # Rule 1: large amount
    if tx["amount"] >= LARGE_AMOUNT:
        reasons.append(f"Large amount (R{LARGE_AMOUNT:,.0f} or more)")

    # Rule 2: velocity. Count this account's earlier transactions in the window.
    earlier = conn.execute(
        "SELECT COUNT(*) FROM transactions "
        "WHERE account_id = ? AND timestamp >= ? AND timestamp <= ?",
        (tx["account_id"], window_start, tx["timestamp"]),
    ).fetchone()[0]
    if earlier + 1 >= VELOCITY_LIMIT:  # +1 counts the transaction being checked
        reasons.append(f"{VELOCITY_LIMIT} or more transactions within 10 minutes")

    # Rule 3: possible duplicate payment
    duplicate = conn.execute(
        "SELECT 1 FROM transactions "
        "WHERE account_id = ? AND amount = ? AND merchant = ? "
        "AND timestamp >= ? AND timestamp <= ? LIMIT 1",
        (tx["account_id"], tx["amount"], tx["merchant"], window_start, tx["timestamp"]),
    ).fetchone()
    if duplicate:
        reasons.append("Possible duplicate payment")

    return reasons


def check_transaction(conn, data):
    """
    The whole job for one request: validate, apply rules, save.
    Returns (http_status_code, response_dictionary).
    """
    tx, errors = validate_transaction(data)
    if errors:
        return 400, {"errors": errors}

    reasons = evaluate(conn, tx)
    status = "flagged" if reasons else "approved"
    tx_id = save_transaction(conn, tx, status, reasons)
    return 201, {"id": tx_id, "status": status, "reasons": reasons}


# ---------------------------------------------------------------------------
# WEB LAYER: turns web requests into calls to the functions above
# ---------------------------------------------------------------------------
class TransactionHandler(BaseHTTPRequestHandler):
    db_path = DB_FILE
    quiet = False

    def log_message(self, format, *args):
        if not self.quiet:
            super().log_message(format, *args)

    def send_json(self, code, body):
        payload = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        url = urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]

        if parts == ["health"]:
            self.send_json(200, {"status": "ok"})
            return

        conn = connect(self.db_path)
        try:
            if parts == ["transactions"]:
                status = parse_qs(url.query).get("status", [None])[0]
                self.send_json(200, list_transactions(conn, status))
            elif len(parts) == 2 and parts[0] == "transactions":
                if not parts[1].isdigit():
                    self.send_json(400, {"errors": ["id must be a whole number"]})
                    return
                found = get_transaction(conn, int(parts[1]))
                if found is None:
                    self.send_json(404, {"errors": ["transaction not found"]})
                else:
                    self.send_json(200, found)
            else:
                self.send_json(404, {"errors": ["no such page"]})
        finally:
            conn.close()

    def do_POST(self):
        if urlparse(self.path).path != "/transactions":
            self.send_json(404, {"errors": ["no such page"]})
            return

        try:
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self.send_json(400, {"errors": ["request body is not valid JSON"]})
            return

        conn = connect(self.db_path)
        try:
            code, body = check_transaction(conn, data)
        finally:
            conn.close()
        self.send_json(code, body)


def make_server(db_path=DB_FILE, host=HOST, port=PORT, quiet=False):
    """Create (but do not start) a server that uses the given database file."""
    handler = type("BoundHandler", (TransactionHandler,), {"db_path": db_path, "quiet": quiet})
    return HTTPServer((host, port), handler)


def main():
    server = make_server()
    print(f"Transaction Check API running at http://{HOST}:{PORT}")
    print("Press Ctrl + C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
