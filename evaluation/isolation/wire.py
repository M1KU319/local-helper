"""Use only an already active Basalt worker. No model selection or external services."""
import json
from ipaddress import IPv4Address, IPv4Network
import os
from urllib.parse import urlsplit
from contextlib import nullcontext
from threading import Lock
from time import monotonic
import httpx

def endpoint(value):
    u = urlsplit(value)
    if (u.scheme not in ("http", "https") or u.path != "/v1" or u.query or u.fragment or
            u.username is not None or u.password is not None or u.port is None):
        raise ValueError("explicit private Basalt endpoint required")
    ip = IPv4Address(u.hostname)
    if not any(ip in IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")):
        raise ValueError("private Basalt endpoint required")
    return f"{u.scheme}://{ip}:{u.port}/v1"


URL = endpoint(os.environ["LH_TRIAL_URL"]) if os.environ.get("LH_TRIAL_URL") else None
MODELS = {"A": "qwen4-35b-a3b", "B": "qwen4-35b-a3b", "C": "mistral-5-nano", "D": "mistral-5-nano"}


def status(client):
    data = client.get(URL + "/status", timeout=5.0).raise_for_status().json()
    # Never log active prompts, worker history or server configuration.
    return {"model": data["model"], "loaded": data["loaded"] is True,
            "moving": bool(data["loading"] or data["swap"]),
            "busy": int(data["activity"]["in_flight"]) + int(data["concurrency"]["queued"])}


def inventory(client):
    info = client.get(URL + "/models", timeout=5.0).raise_for_status().json()["data"]
    return [dict(id=m["id"], context_length=m.get("context_length") or m.get("max_model_len"),
                 efforts=(m.get("reasoning") or {}).get("supported_efforts"),
                 default_effort=(m.get("reasoning") or {}).get("default_effort"),
                 quantization=m.get("quantization"), backend=m.get("backend"),
                 template=m.get("chat_template_id"))
            for m in info if m.get("id") in MODELS.values()]


class ActiveOnly(httpx.BaseTransport):
    """All actual requests are isolated to one known private endpoint."""
    def __init__(self, model):
        if not URL or model not in MODELS.values():
            raise ValueError("unregistered worker")
        self.model = model
        self.net = httpx.HTTPTransport(retries=0, trust_env=False)
        self.control = httpx.Client(trust_env=False, follow_redirects=False)

    def handle_request(self, request):
        url = str(request.url)
        if (request.method, url) not in {
                ("GET", URL + "/status"), ("GET", URL + "/models"),
                ("POST", URL + "/chat/completions"), ("POST", URL[:-3] + "/tokenize")}:
            raise httpx.RequestError("isolated endpoint only")
        if request.method == "POST":
            if request.headers.get("authorization") or json.loads(request.content)["model"] != self.model:
                raise httpx.RequestError("unexpected model")
            s = status(self.control)
            if not s["loaded"] or s["moving"] or s["model"] != self.model or s["busy"]:
                raise httpx.RequestError("no idle already-loaded worker for this arm")
        return self.net.handle_request(request)

    def close(self):
        self.net.close()
        self.control.close()


def capture(records, original, budget):
    # Keep the exact delivered envelope and response before the application's
    # JSON decoder. Never record transport headers or reasoning fields.
    # Basalt has a single running slot. Queue simultaneous calls from this
    # same isolated trial locally before checking that nobody else is using it.
    slot = Lock() if budget is not None else nullcontext()

    def traced(self, body, usage, abort):
        entered = monotonic()
        with slot:
            yield from measure(self, body, usage, abort, entered)

    def measure(self, body, usage, abort, entered):
        start = monotonic()
        fields = list(body["response_format"]["json_schema"]["schema"].get("properties", {}))
        entry = {"index": len(records), "fields": fields, "body": body, "wire": "", "usage": {}}
        if budget is not None:
            entry["queue_ms"] = round((start-entered)*1000, 2)
        records.append(entry)
        if budget is not None:
            remaining = budget - sum(x["usage"].get("completion_tokens", 0) for x in records)
            if len(records) > 24 or body["max_tokens"] > remaining:
                entry["blocked"] = "trial_limit"
                raise httpx.RequestError("matched experiment limit")
        try:
            for chunk in original(self, body, usage, abort):
                entry["wire"] += chunk
                yield chunk
        except BaseException as error:
            entry["error"] = type(error).__name__
            raise
        finally:
            entry["ms"] = round((monotonic()-start)*1000, 2)
            entry["usage"] = dict(usage)
            try:
                entry["raw"] = json.loads(entry["wire"])
            except ValueError:
                entry["raw"] = None
    return traced
