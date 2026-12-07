"""
Tests for transaction_api.py
Run them with:  python -m unittest -v
"""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import transaction_api as api


def tx(account="acc-1", amount=100.0, merchant="Shop", timestamp="2026-12-07T10:00:00"):
    return {"account_id": account, "amount": amount, "merchant": merchant, "timestamp": timestamp}


class TestValidation(unittest.TestCase):
    def test_valid_transaction_is_cleaned(self):
        clean, errors = api.validate_transaction(
            {"account_id": " acc-1 ", "amount": 10.555, "merchant": " Shop ", "timestamp": "2026-12-07T10:00:00"}
        )
        self.assertEqual(errors, [])
        self.assertEqual(clean["account_id"], "acc-1")
        self.assertEqual(clean["merchant"], "Shop")
        self.assertEqual(clean["timestamp"], "2026-12-07T10:00:00")

    def test_missing_fields_give_errors(self):
        _, errors = api.validate_transaction({})
        self.assertEqual(len(errors), 3)

    def test_negative_and_zero_amounts_are_refused(self):
        for bad in (-5, 0):
            _, errors = api.validate_transaction(tx(amount=bad))
            self.assertIn("amount must be greater than zero", errors)

    def test_text_amount_is_refused(self):
        _, errors = api.validate_transaction(tx(amount="100"))
        self.assertTrue(any("must be a number" in e for e in errors))

    def test_true_is_not_a_valid_amount(self):
        _, errors = api.validate_transaction(tx(amount=True))
        self.assertTrue(errors)

    def test_bad_timestamp_is_refused(self):
        _, errors = api.validate_transaction(tx(timestamp="yesterday"))
        self.assertTrue(any("timestamp" in e for e in errors))

    def test_missing_timestamp_defaults_to_now(self):
        data = tx()
        del data["timestamp"]
        clean, errors = api.validate_transaction(data)
        self.assertEqual(errors, [])
        self.assertIn("T", clean["timestamp"])

    def test_timezone_is_converted_to_utc(self):
        clean, _ = api.validate_transaction(tx(timestamp="2026-12-07T12:00:00+02:00"))
        self.assertEqual(clean["timestamp"], "2026-12-07T10:00:00")

    def test_body_must_be_an_object(self):
        _, errors = api.validate_transaction([1, 2, 3])
        self.assertEqual(errors, ["request body must be a JSON object"])


class TestRules(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.conn = api.connect(os.path.join(self.folder.name, "t.db"))

    def tearDown(self):
        self.conn.close()
        self.folder.cleanup()

    def send(self, **kwargs):
        return api.check_transaction(self.conn, tx(**kwargs))

    def test_normal_transaction_is_approved(self):
        code, body = self.send()
        self.assertEqual((code, body["status"], body["reasons"]), (201, "approved", []))

    def test_large_amount_is_flagged(self):
        _, body = self.send(amount=50000)
        self.assertEqual(body["status"], "flagged")
        self.assertTrue(any("Large amount" in r for r in body["reasons"]))

    def test_just_below_the_limit_is_approved(self):
        _, body = self.send(amount=49999.99)
        self.assertEqual(body["status"], "approved")

    def test_third_transaction_in_ten_minutes_is_flagged(self):
        self.send(amount=1, merchant="A", timestamp="2026-12-07T10:00:00")
        _, second = self.send(amount=2, merchant="B", timestamp="2026-12-07T10:03:00")
        _, third = self.send(amount=3, merchant="C", timestamp="2026-12-07T10:06:00")
        self.assertEqual(second["status"], "approved")
        self.assertEqual(third["status"], "flagged")
        self.assertTrue(any("within 10 minutes" in r for r in third["reasons"]))

    def test_transactions_far_apart_are_not_flagged(self):
        self.send(amount=1, merchant="A", timestamp="2026-12-07T09:00:00")
        self.send(amount=2, merchant="B", timestamp="2026-12-07T09:30:00")
        _, third = self.send(amount=3, merchant="C", timestamp="2026-12-07T10:00:00")
        self.assertEqual(third["status"], "approved")

    def test_velocity_is_per_account(self):
        self.send(account="a", amount=1, merchant="A", timestamp="2026-12-07T10:00:00")
        self.send(account="b", amount=2, merchant="B", timestamp="2026-12-07T10:01:00")
        _, third = self.send(account="c", amount=3, merchant="C", timestamp="2026-12-07T10:02:00")
        self.assertEqual(third["status"], "approved")

    def test_duplicate_payment_is_flagged(self):
        self.send(amount=120, merchant="Fuel Stop", timestamp="2026-12-07T10:00:00")
        _, again = self.send(amount=120, merchant="Fuel Stop", timestamp="2026-12-07T10:04:00")
        self.assertEqual(again["status"], "flagged")
        self.assertIn("Possible duplicate payment", again["reasons"])

    def test_same_amount_at_a_different_merchant_is_not_a_duplicate(self):
        self.send(amount=120, merchant="Fuel Stop", timestamp="2026-12-07T10:00:00")
        _, other = self.send(amount=120, merchant="Bakery", timestamp="2026-12-07T10:04:00")
        self.assertEqual(other["status"], "approved")

    def test_invalid_transaction_is_not_saved(self):
        code, body = self.send(amount=-1)
        self.assertEqual(code, 400)
        self.assertEqual(api.list_transactions(self.conn), [])

    def test_multiple_reasons_can_apply(self):
        self.send(amount=60000, merchant="Dealer", timestamp="2026-12-07T10:00:00")
        _, again = self.send(amount=60000, merchant="Dealer", timestamp="2026-12-07T10:01:00")
        self.assertEqual(len(again["reasons"]), 2)


class TestHttp(unittest.TestCase):
    """Starts a real server on a spare port and talks to it over HTTP."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        db = os.path.join(cls.folder.name, "http.db")
        cls.server = api.make_server(db_path=db, port=0, quiet=True)  # port 0 = any free port
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.folder.cleanup()

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        request = urllib.request.Request(self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            body = json.loads(error.read())
            error.close()  # close the response so Python doesn't warn about it
            return error.code, body

    def test_health(self):
        self.assertEqual(self.call("GET", "/health"), (200, {"status": "ok"}))

    def test_post_returns_201_and_can_be_read_back(self):
        code, body = self.call("POST", "/transactions", tx(account="http-1", amount=5))
        self.assertEqual(code, 201)
        code, found = self.call("GET", f"/transactions/{body['id']}")
        self.assertEqual(code, 200)
        self.assertEqual(found["account_id"], "http-1")

    def test_flagged_filter(self):
        self.call("POST", "/transactions", tx(account="http-2", amount=99999))
        code, flagged = self.call("GET", "/transactions?status=flagged")
        self.assertEqual(code, 200)
        self.assertTrue(flagged)
        self.assertTrue(all(item["status"] == "flagged" for item in flagged))

    def test_invalid_input_gives_400_with_errors(self):
        code, body = self.call("POST", "/transactions", {"amount": -1})
        self.assertEqual(code, 400)
        self.assertTrue(body["errors"])

    def test_broken_json_gives_400(self):
        code, body = self.call("POST", "/transactions", raw=b"{not json")
        self.assertEqual(code, 400)

    def test_unknown_transaction_gives_404(self):
        code, _ = self.call("GET", "/transactions/999999")
        self.assertEqual(code, 404)

    def test_non_numeric_id_gives_400(self):
        code, _ = self.call("GET", "/transactions/abc")
        self.assertEqual(code, 400)

    def test_unknown_page_gives_404(self):
        self.assertEqual(self.call("GET", "/nothing")[0], 404)
        self.assertEqual(self.call("POST", "/nothing", {})[0], 404)


if __name__ == "__main__":
    unittest.main()
