"""
Sends sample transactions to the running API so you can see it work.

1. In one terminal, start the API:   python transaction_api.py
2. In a SECOND terminal, run this:   python send_samples.py
"""

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"


def call(method, path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:  # 400, 404 and so on
        return error.code, json.loads(error.read())
    except urllib.error.URLError:
        print("Could not reach the API. Is `python transaction_api.py` running?")
        raise SystemExit(1)


def show(title, method, path, body=None):
    code, answer = call(method, path, body)
    print(f"\n{title}\n  {method} {path} -> {code}\n  {answer}")


samples = [
    ("1. A normal purchase", {"account_id": "acc-001", "amount": 250.00, "merchant": "Corner Shop"}),
    ("2. A very large payment", {"account_id": "acc-002", "amount": 75000, "merchant": "Car Dealer"}),
    ("3. Duplicate: first payment", {"account_id": "acc-004", "amount": 120.00, "merchant": "Fuel Stop"}),
    ("4. Duplicate: same payment again", {"account_id": "acc-004", "amount": 120.00, "merchant": "Fuel Stop"}),
    ("5. Velocity: first", {"account_id": "acc-003", "amount": 10.00, "merchant": "Kiosk A"}),
    ("6. Velocity: second", {"account_id": "acc-003", "amount": 20.00, "merchant": "Kiosk B"}),
    ("7. Velocity: third", {"account_id": "acc-003", "amount": 30.00, "merchant": "Kiosk C"}),
    ("8. Invalid: negative amount", {"account_id": "acc-005", "amount": -5, "merchant": "Shop"}),
]

for title, body in samples:
    show(title, "POST", "/transactions", body)

show("All flagged transactions", "GET", "/transactions?status=flagged")
show("One transaction by id", "GET", "/transactions/1")
show("A transaction that does not exist", "GET", "/transactions/9999")
