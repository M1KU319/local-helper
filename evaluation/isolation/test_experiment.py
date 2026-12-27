"""No connections. Check experiment cells and the model-selection boundary."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch, Mock

import httpx

import experiment
from test_assess import fixture, records
import wire


class Experiment(TestCase):
    def test_matrix(self):
        data = records()
        cov = experiment.coverage(data)
        self.assertTrue(cov["mock"]["complete"])
        self.assertEqual(cov["native"]["missing"], {"A": 12, "B": 16, "C": 12, "D": 16})
        jobs = experiment.schedule(wire.MODELS.values())
        self.assertEqual(len(jobs), 56)
        self.assertEqual(jobs, experiment.schedule(wire.MODELS.values()))
        for job in jobs:
            g = job["group"]
            row = fixture(job["case"], "B" if g in "BD" else "A")
            for call in row["transport"]:
                call["body"]["model"] = wire.MODELS[g]
            data.append(dict(row, **job, mode="native", backend="Basalt", requested_model=wire.MODELS[g]))
        self.assertTrue(experiment.coverage(data)["native"]["complete"])
        self.assertFalse(experiment.coverage(data[:-1])["native"]["complete"])
        with self.assertRaises(ValueError):
            experiment.coverage(data + [data[0]])
        changed = deepcopy(data[-1])
        changed["transport"][0]["body"]["model"] = "wrong"
        with self.assertRaises(ValueError):
            experiment.coverage([changed])
        with self.assertRaises(ValueError):
            experiment.coverage([dict(changed, version="other")])

    def test_no_implicit_or_public_destination(self):
        for url in ("https://example.org:8080/v1", "http://10.1.2.3:8080/v1/other",
                    "http://192.168.1.19:8080/v1?auth=secret", "http://1.1.1.1:8080/v1",
                    "http://a:b@127.0.0.1:8080/v1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                wire.endpoint(url)
        with patch.object(wire, "URL", None), self.assertRaises(ValueError):
            wire.ActiveOnly(wire.MODELS["A"])

    def test_only_idle_loaded_requests_without_credentials(self):
        host = wire.endpoint("http://127.0.0.1:8080/v1")
        model = wire.MODELS["B"]
        current = dict(loaded=True, moving=False, busy=0, model=model)
        with patch.object(wire, "URL", host), patch.object(wire, "status") as status:
            with wire.ActiveOnly(model) as t, patch.object(t.net, "handle_request", Mock()) as send:
                def post(path="/chat/completions", who=model, headers=None):
                    t.handle_request(httpx.Request("POST", host + path, headers=headers,
                                                   content=json.dumps({"model": who}).encode()))
                for failure in (dict(loaded=False), dict(moving=True), dict(busy=1), dict(model="different")):
                    status.return_value = {**current, **failure}
                    with self.assertRaises(httpx.RequestError):
                        post()
                status.return_value = current
                for change in (dict(path="/load"), dict(who="different"), dict(headers={"authorization": "untrusted"})):
                    with self.assertRaises(httpx.RequestError):
                        post(**change)
                send.assert_not_called()
                post()
                send.assert_called_once()


    def test_parallel_trial_requests_queue_before_admission(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        busy, waiting, release = Event(), Event(), Event()
        calls, records = [], []
        body = dict(max_tokens=9, response_format=dict(json_schema=dict(schema={})))

        def provider(label, request, usage, abort):
            calls.append(label)
            if label == "search":
                busy.set()
                assert release.wait(5)
            usage["completion_tokens"] = 2
            yield "{}"

        traced = wire.capture(records, provider, budget=11)
        def invoke(label):
            if label == "why":
                waiting.set()
            return list(traced(label, body, {}, None))

        with ThreadPoolExecutor(2) as pool:
            search = pool.submit(invoke, "search")
            self.assertTrue(busy.wait(5))
            why = pool.submit(invoke, "why")
            self.assertTrue(waiting.wait(5))
            self.assertEqual(calls, ["search"])
            release.set()
            self.assertEqual(search.result(), why.result())
        self.assertEqual(calls, ["search", "why"])
        self.assertTrue(all(x["queue_ms"] >= 0 and x["raw"] == {} for x in records))
        with self.assertRaises(httpx.RequestError):
            invoke("over budget")
        self.assertEqual(calls, ["search", "why"])
        self.assertEqual(records[-1]["blocked"], "trial_limit")

    def test_rejected_read_has_evidence_without_a_final_action(self):
        from decision import rejected_reads, requested
        from test_assess import native_cell, rewrite

        row = native_cell(fixture("reference"))
        call, = [q for q in row["transport"] if "actions" in q["fields"]]
        audit, = [e["payload"] for e in row["after"]["events"] if e["kind"] == "audit.correct"]
        self.assertIsNone(rejected_reads(row))
        self.assertIsNone(requested(row))

        rewrite(call, dict(actions=[], read=dict(resource="mail_threads", limit=2)))
        audit["found"] = [dict(task="actions", raw=call["raw"], result=dict(code="missing_mail_source"))]
        audit["outcome"] = dict(effects=[], error="missing_mail_source")
        audit["result"] = dict(code="missing_mail_source")
        ev = rejected_reads(row)
        self.assertTrue(ev["recall"])
        self.assertEqual(ev["steps"], [dict(index=call["index"], resource="mail_threads", code="missing_mail_source")])
        self.assertIs(requested(row), call)

        retry = deepcopy(call)
        retry["index"] = len(row["transport"])
        row["transport"].append(retry)
        audit["found"].append(deepcopy(audit["found"][0]))
        self.assertIs(requested(row), call)
        audit["found"][0]["result"]["code"] = "read"
        self.assertIs(requested(row), retry)
        for change in ("missing_wire", "bad_trace", "not_sent", "mismatch", "effects"):
            twin = deepcopy(row)
            a, = [e["payload"] for e in twin["after"]["events"] if e["kind"] == "audit.correct"]
            if change == "missing_wire":
                twin["transport"][-1]["wire"] = ""
            elif change == "bad_trace":
                a["found"].pop()
            elif change == "not_sent":
                twin["transport"][-1]["blocked"] = "trial_limit"
            elif change == "mismatch":
                a["result"]["code"] = "read"
            else:
                a["outcome"]["effects"] = [{"id": "unexpected"}]
            with self.subTest(change=change):
                self.assertIsNone(rejected_reads(twin))
                self.assertIsNone(requested(twin))
