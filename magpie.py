"""Bounded loopback model hints using a closed, content-free feature vocabulary."""

import http.client
import json
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_MODEL = "lobsterai/glm-5.3-flash"
SCAN_MODELS = (DEFAULT_MODEL, "lobsterai/deepseek-v4-flash")
MODELS = (*SCAN_MODELS, "lobsterai/MiniMax-M3")
HINTS = frozenset({"appointment", "order", "payment", "delivery"})
FEATURES = frozenset({"qualified_wording", "transfer_wording", "attachment_reference",
                      "quoted_content", "case_missing"})
FOCI = ("appointment", "order", "payment", "delivery", "mixed", "unknown")
MAX_CALLS = 2
MAX_OUTPUT_TOKENS = 128
TIMEOUT_SECONDS = 8

PROMPT = (
    "Use only the following abstract flags to choose the queue for human follow-up. "
    "Output exactly one lowercase word: appointment, order, payment, delivery, mixed, or unknown. "
    "One topic means use its label. Multiple topics means mixed. No topics means unknown. "
    "Flags never prove that any event happened.\n"
)


class RouteError(Exception):
    pass


def load_route(model, config_dir=None):
    config_dir = config_dir or Path.home() / ".codex"
    try:
        with (config_dir / "config.toml").open("rb") as stream:
            provider = tomllib.load(stream)["model_providers"]["magpie"]
        with (config_dir / "magpie-desktop-models.json").open(encoding="utf-8") as stream:
            catalog = json.load(stream)["models"]
        endpoint = urlsplit(provider["base_url"])
        port = endpoint.port
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        raise RouteError("magpie_config_unavailable") from None
    if (endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "::1"} or
            not port or endpoint.path.rstrip("/") != "/v1" or "@" in endpoint.netloc or
            endpoint.query or endpoint.fragment or
            provider.get("wire_api") != "responses"):
        raise RouteError("magpie_route_not_allowed")
    if model not in MODELS or not isinstance(catalog, list):
        raise RouteError("magpie_model_not_allowed")
    for entry in catalog:
        if isinstance(entry, dict) and entry.get("slug") == model:
            levels = entry.get("supported_reasoning_levels", [])
            if not isinstance(levels, list):
                raise RouteError("magpie_effort_not_allowed")
            effort = "off" if any(isinstance(level, dict) and level.get("effort") == "off"
                                  for level in levels) else None
            if effort is None and (levels or model != "lobsterai/MiniMax-M3"):
                raise RouteError("magpie_effort_not_allowed")
            return endpoint.hostname, port, effort
    raise RouteError("magpie_model_not_in_catalog")


def api_request(host, port, payload):
    connection = http.client.HTTPConnection(host, port, timeout=TIMEOUT_SECONDS)
    try:
        connection.request("POST", "/v1/responses", json.dumps(payload).encode(),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise RouteError(f"http_{response.status}")
        data = response.read(65_537)
        if len(data) > 65_536:
            raise RouteError("response_too_large")
        return json.loads(data)
    finally:
        connection.close()


def parse_usage(usage):
    result = {}
    if isinstance(usage, dict):
        for name in ("input_tokens", "output_tokens", "total_tokens"):
            count = usage.get(name)
            if type(count) is int and count >= 0:
                result[name] = count
        details = usage.get("output_tokens_details")
        if isinstance(details, dict):
            count = details.get("reasoning_tokens")
            if type(count) is int and count >= 0:
                result["reasoning_tokens"] = count
    return result or None


def response_focus(data):
    containers = data.get("output")
    if not isinstance(containers, list):
        raise RouteError("invalid_response")
    parts = [
        part.get("text") for item in containers
        if isinstance(item, dict) and item.get("type") == "message" and isinstance(item.get("content"), list)
        for part in item["content"]
        if isinstance(part, dict) and part.get("type") == "output_text" and isinstance(part.get("text"), str)
    ]
    value = "".join(parts).strip().lower()
    if value not in FOCI:
        raise RouteError("invalid_model_hint")
    return value


class Magpie:
    def __init__(self, model=DEFAULT_MODEL, limit=MAX_CALLS):
        self.model = model
        self.limit = min(max(limit, 0), MAX_CALLS)
        self.calls = 0
        self.attempts = []
        self.cache = {}
        self.route = None
        self.blocked = None

    def suggest(self, hints, features):
        if not set(hints) <= HINTS or not set(features) <= FEATURES:
            raise ValueError("unexpected model feature")
        key = (tuple(sorted(set(hints))), tuple(sorted(set(features))))
        if key not in self.cache:
            self.cache[key] = self.ask(*key)
        return self.cache[key]

    def ask(self, hints, features):
        if self.blocked:
            return {"status": self.blocked}
        if self.calls >= self.limit:
            return {"status": "model_budget_exhausted"}
        telemetry = {"requested_model": self.model, "reported_model": None,
                     "requested_effort": None, "usage": None}
        start = time.perf_counter()
        try:
            if self.route is None:
                self.route = load_route(self.model)
            host, port, effort = self.route
            telemetry["requested_effort"] = effort
            payload = {
                "model": self.model,
                "input": PROMPT + json.dumps({"topics": hints, "flags": features}),
                "max_output_tokens": MAX_OUTPUT_TOKENS,
                "store": False,
            }
            if effort is not None:
                payload["reasoning"] = {"effort": effort}
            self.calls += 1
            data = api_request(host, port, payload)
            if not isinstance(data, dict):
                raise RouteError("invalid_response")
            reported = data.get("model")
            telemetry["reported_model"] = reported if reported in MODELS else None
            telemetry["usage"] = parse_usage(data.get("usage"))
            if reported != self.model:
                raise RouteError("model_mismatch")
            if data.get("status") != "completed":
                raise RouteError("response_not_completed")
            focus = response_focus(data)
            status = "ok"
        except RouteError as error:
            status = str(error)
        except TimeoutError:
            status = "timeout"
        except (ValueError, RecursionError, http.client.HTTPException):
            status = "invalid_response"
        except OSError:
            status = "loopback_unreachable"
        if status != "ok":
            self.blocked = status
        telemetry.update(status=status, latency_ms=round((time.perf_counter() - start) * 1000, 2))
        self.attempts.append(telemetry)
        return {"status": status, "focus": focus} if status == "ok" else {"status": status}
