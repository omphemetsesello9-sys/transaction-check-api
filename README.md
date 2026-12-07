# Transaction Check API

A small web service that checks payments for suspicious activity. You send it a transaction, and it stores it and replies with **approved** or **flagged**, plus the reasons.

## The problem
Banks and fintechs must screen payments as they happen, not hours later. This project is a small version of that idea: a service other programs can call to check a payment, built the way real back-end services are built (an API, input validation, a database, correct error codes and tests).

## Flagging rules
| Rule | A transaction is flagged when |
|---|---|
| Large amount | the amount is R50,000 or more |
| Velocity | the account made 3 or more transactions within 10 minutes |
| Duplicate | the same account, amount and merchant appear again within 10 minutes |

A transaction can break more than one rule, and every reason is returned.

## Endpoints
| Method | Path | What it does |
|---|---|---|
| POST | `/transactions` | check and store one transaction (201, or 400 if invalid) |
| GET | `/transactions` | list transactions; add `?status=flagged` to filter |
| GET | `/transactions/<id>` | one transaction (404 if it doesn't exist) |
| GET | `/health` | confirms the service is running |

Example request body:
```json
{"account_id": "acc-001", "amount": 250.00, "merchant": "Corner Shop"}
```
Example reply:
```json
{"id": 1, "status": "approved", "reasons": []}
```
`timestamp` (like `2026-12-07T10:30:00`) is optional. If it is left out, the current UTC time is used.

## How to run
You need Python 3. There is nothing to install: it uses only the standard library.

1. Start the API:
   ```
   python transaction_api.py
   ```
2. In a second terminal, send sample transactions:
   ```
   python send_samples.py
   ```
3. Run the tests:
   ```
   python -m unittest -v
   ```

To start with a clean database, stop the API and delete `transactions.db`.

## Design decisions
- **Validation first.** Input is checked before anything is saved, and every problem is reported in one reply.
- **Correct status codes.** 201 created, 400 bad request, 404 not found.
- **Rules are separate from the web layer**, so they can be tested without starting a server.
- **Timestamps are converted to UTC**, so accounts in different time zones are compared fairly.
- **One database connection per request**, which keeps the server simple and safe.

## Tested
27 automated tests cover validation, each rule (including near-miss cases), and the HTTP layer against a real running server.

## Limitations and next steps
- All data is synthetic. No real customer or bank data is used.
- The built-in Python server handles one request at a time. A production service would use a framework and a production server.
- No authentication yet. A real API would require API keys or tokens.
- Rules use fixed limits. A real system would make them configurable and add many more.
- Next: deploy it to a cloud service.
