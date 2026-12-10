import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import os
import unittest
from unittest.mock import patch
from app import compiler as c

PRACTICE = ["If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.", "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules.", 'If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.']


def wrap(expr):
    return f"If {expr}, hold it for the analysts as an account takeover, and keep checking the rest."


def compile_texts(*texts):
    return asyncio.run(c.compile_ruleset({
        "version": "v", "default": {"decision": "DECLINE", "reason": "NONE"},
        "rules": [{"id": str(i), "enabled": i % 2 == 0, "priority": i, "text": text}
                  for i, text in enumerate(texts)]}))


class CompilerTests(unittest.TestCase):
    def setUp(self):
        c.CACHE.clear()
        self.enterContext(patch.dict(os.environ))
        for name in ("CHAT_URL", "API_KEY", "MODEL"):
            os.environ.pop("NIGHT_WATCH_" + name, None)

    def test_practice(self):
        result = compile_texts(*PRACTICE)
        first, second, third = result["rules"]
        expected = {"all": [
            c.leaf("f.mins_since_sim_swap", "lte", 60), c.leaf("counterparty.is_new", "eq", True),
            {"any": [c.leaf("event.amount", "gte", 50000), c.leaf("f.out_count_10m", "gte", 1)]}]}
        assert first["when"] == second["when"] == expected
        for rule in (first, second):
            assert rule["then"] == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}
            assert rule["stop"] is True
        assert third["when"] == {"all": [c.leaf("f.failed_logins_45m", "gte", 2),
                                         c.leaf("f.mins_since_sim_swap", "lte", 60)]}
        assert third["then"] == {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}
        assert third["stop"] is False


    def test_conditions(self):
        for expr, expected in [
        ('the memo contains any of these, ignoring case: "Cash and ধন", "or"', c.leaf("event.memo", "contains_any", ["Cash and ধন", "or"])),
        ('the amount equals the string "7000"', c.leaf("event.amount", "eq", "7000")),
        ('the payee is new equals the number 1', c.leaf("counterparty.is_new", "eq", 1)),
        ('the memo is missing or null', c.leaf("event.memo", "is_missing", None)),
        ('the merchant country is none of these: "BD"', c.leaf("event.merchant.country", "not_in", ["BD"])),
        ('all of an empty list of conditions are met, which is always true', {"all": []}),
        ('it is not the case that the account already made at least 3 outgoing payments in the 45 minutes before this one',
         {"not": c.leaf("f.out_count_45m", "gte", 3)}),
        ('the amount is less than -5', c.leaf("event.amount", "lt", -5)),
    ]:
            with self.subTest(expr=expr):
                assert compile_texts(wrap(expr))["rules"][0]["when"] == expected


    def test_feature_names(self):
        for name, windows in c.MEASUREMENTS:
            for window, fact in windows.items():
                with self.subTest(fact=fact):
                    result = compile_texts(wrap(f"the {name} in the previous {window} minutes is more than 1"))
                    assert result["rules"][0]["when"] == c.leaf("f." + fact, "gt", 1)


    def test_partial_failure_and_cache(self):
        result = compile_texts(PRACTICE[0], "unfinished", PRACTICE[0])
        assert result.failed_ids == ["1"]
        assert [(r["id"], r["priority"]) for r in result["rules"]] == [("0", 0), ("2", 2)]
        result["rules"][0]["then"].clear()
        def unexpected_call(text):
            raise AssertionError("cache miss")
        self.enterContext(patch.object(c, "local_translation", unexpected_call))
        assert compile_texts(PRACTICE[0])["rules"][0]["then"]["freeze"]
        assert compile_texts() == {"version": "v", "default": {"decision": "DECLINE", "reason": "NONE"}, "rules": []}


    def test_provider_integration(self):
        expected = c.local_translation(PRACTICE[2])
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert json.loads(request["messages"][-1]["content"]) == ["free wording", "bad rule"]
                data = json.dumps({"choices": [{"message": {"content": json.dumps(
                    {"0": expected, "1": {"when": False}})}}]}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(data)
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.handle_request, daemon=True)
            thread.start()
            os.environ["NIGHT_WATCH_CHAT_URL"] = f"http://127.0.0.1:{server.server_port}/chat/completions"
            os.environ["NIGHT_WATCH_MODEL"] = "test"
            result = compile_texts("free wording", "bad rule")
            thread.join(2)
        assert result["rules"][0]["when"] == expected["when"]
        assert result.failed_ids == ["1"]
