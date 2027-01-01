"""Deterministic, local model selection and bounded retry policy (schema v1).

This module does not discover models, authenticate, make requests, or launch
processes. Runners supply the catalog, estimates and authoritative receipts.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from enum import Enum
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from typing import Optional, Tuple


SCHEMA_VERSION = 1
_MAX_NUMBER = 10**12
_MAX_INPUT_BYTES = 1024 * 1024
_MAX_OFFERS = 1000
_IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")
_OBJECTIVES = {"economy", "speed", "quality"}


class RoutingError(ValueError):
    """Invalid or unsatisfiable routing request; messages contain no inputs."""


def _need(condition, reason):
    if not condition:
        raise RoutingError(reason)


def _ident(value, reason):
    _need(isinstance(value, str) and bool(_IDENT.fullmatch(value)), reason)


def _number(value, minimum, maximum, reason):
    _need(type(value) is int and minimum <= value <= maximum, reason)


def _capabilities(values):
    _need(isinstance(values, tuple) and len(values) <= 64, "invalid capabilities")
    for value in values:
        _ident(value, "invalid capability")
    _need(len(set(values)) == len(values), "duplicate capability")


def _digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return sha256(canonical.encode("ascii")).hexdigest()


def _mapping(raw, fields, required):
    _need(isinstance(raw, dict), "invalid document")
    keys = set(raw)
    _need(required <= keys <= fields, "invalid schema fields")
    return dict(raw)


def _schema(raw):
    _need(type(raw.get("schema_version")) is int and raw["schema_version"] == SCHEMA_VERSION,
          "unsupported schema version")
    raw.pop("schema_version")


@dataclass(frozen=True)
class Offer:
    """One explicitly priced model/effort combination from an authorized catalog."""
    provider: str
    model: str
    effort: str
    effort_rank: int
    quality: int
    capabilities: Tuple[str, ...]
    context_window: int
    max_output_tokens: int
    input_price_microusd_per_million: int
    output_price_microusd_per_million: int
    latency_ms: int

    def validate(self):
        for value in (self.provider, self.model, self.effort):
            _ident(value, "invalid offer identity")
        _capabilities(self.capabilities)
        _number(self.effort_rank, 0, 100, "invalid effort rank")
        _number(self.quality, 0, 100, "invalid quality rank")
        _number(self.context_window, 1, _MAX_NUMBER, "invalid context limit")
        _number(self.max_output_tokens, 1, self.context_window, "invalid output limit")
        _number(self.input_price_microusd_per_million, 0, _MAX_NUMBER, "invalid input price")
        _number(self.output_price_microusd_per_million, 0, _MAX_NUMBER, "invalid output price")
        _number(self.latency_ms, 1, _MAX_NUMBER, "invalid latency estimate")

    def canonical(self):
        result = asdict(self)
        result["capabilities"] = sorted(self.capabilities)
        return result

    @classmethod
    def from_dict(cls, raw):
        fields = set(cls.__dataclass_fields__)
        data = _mapping(raw, fields, fields)
        _need(type(data["capabilities"]) is list, "invalid capabilities")
        data["capabilities"] = tuple(data["capabilities"])
        result = cls(**data)
        result.validate()
        return result


@dataclass(frozen=True)
class Catalog:
    offers: Tuple[Offer, ...]

    def validate(self):
        _need(isinstance(self.offers, tuple) and 1 <= len(self.offers) <= _MAX_OFFERS,
              "invalid catalog size")
        identities = set()
        for row in self.offers:
            _need(isinstance(row, Offer), "invalid offer")
            row.validate()
            key = (row.provider, row.model, row.effort)
            _need(key not in identities, "duplicate offer")
            identities.add(key)

    def canonical(self):
        return {"schema_version": SCHEMA_VERSION,
                "offers": [row.canonical() for row in sorted(
                    self.offers, key=lambda a: (a.provider,a.model,a.effort))]}

    @classmethod
    def from_dict(cls, raw):
        fields = {"schema_version", "offers"}
        data = _mapping(raw, fields, fields)
        _schema(data)
        _need(type(data["offers"]) is list and 1 <= len(data["offers"]) <= _MAX_OFFERS,
              "invalid catalog size")
        result = cls(tuple(Offer.from_dict(row) for row in data["offers"]))
        result.validate()
        return result


@dataclass(frozen=True)
class Request:
    """Total cost/time and attempt budget for one task, before execution."""
    request_id: str
    capabilities: Tuple[str, ...]
    input_tokens: int
    output_tokens: int
    budget_microusd: int
    deadline_ms: int
    max_attempts: int = 1
    min_quality: int = 0
    min_effort_rank: int = 0
    provider: Optional[str] = None
    model: Optional[str] = None
    effort: Optional[str] = None
    objective: str = "economy"

    def validate(self):
        _ident(self.request_id, "invalid request identity")
        _capabilities(self.capabilities)
        _number(self.input_tokens, 0, _MAX_NUMBER, "invalid input token count")
        _number(self.output_tokens, 1, _MAX_NUMBER, "invalid output token count")
        _number(self.budget_microusd, 0, _MAX_NUMBER, "invalid budget")
        _number(self.deadline_ms, 1, _MAX_NUMBER, "invalid deadline")
        _number(self.max_attempts, 1, 100, "invalid attempt budget")
        _number(self.min_quality, 0, 100, "invalid quality threshold")
        _number(self.min_effort_rank, 0, 100, "invalid effort threshold")
        for value in (self.provider, self.model, self.effort):
            if value is not None:
                _ident(value, "invalid explicit selection")
        _need(self.model is None or self.provider is not None, "model requires explicit provider")
        _need(isinstance(self.objective, str) and self.objective in _OBJECTIVES,
              "unsupported objective")

    def canonical(self):
        result = asdict(self)
        result["schema_version"] = SCHEMA_VERSION
        result["capabilities"] = sorted(self.capabilities)
        return result

    @classmethod
    def from_dict(cls, raw):
        fields = set(cls.__dataclass_fields__) | {"schema_version"}
        required = {"schema_version", "request_id", "capabilities", "input_tokens", "output_tokens",
                    "budget_microusd", "deadline_ms"}
        data = _mapping(raw, fields, required)
        _schema(data)
        _need(type(data["capabilities"]) is list, "invalid capabilities")
        data["capabilities"] = tuple(data["capabilities"])
        result = cls(**data)
        result.validate()
        return result


@dataclass(frozen=True)
class Route:
    route_id: str
    provider: str
    model: str
    effort: str
    effort_rank: int
    quality: int
    estimated_cost_microusd: int
    estimated_latency_ms: int


@dataclass(frozen=True)
class Plan:
    catalog_digest: str
    digest: str
    request: Request
    routes: Tuple[Route, ...]

    def to_dict(self):
        return {"schema_version": SCHEMA_VERSION, "catalog_digest": self.catalog_digest,
                "plan_digest": self.digest, "request": self.request.canonical(),
                "routes": [asdict(route) for route in self.routes]}


def _cost(offer, request):
    total = (request.input_tokens * offer.input_price_microusd_per_million
             + request.output_tokens * offer.output_price_microusd_per_million)
    return (total + 999_999) // 1_000_000


def _key(route, objective):
    economy = (route.estimated_cost_microusd, route.estimated_latency_ms,
               -route.quality, -route.effort_rank)
    speed = (route.estimated_latency_ms, route.estimated_cost_microusd,
             -route.quality, -route.effort_rank)
    quality = (-route.quality, -route.effort_rank, route.estimated_cost_microusd,
               route.estimated_latency_ms)
    return {"economy": economy, "speed": speed, "quality": quality}[objective] + (
        route.provider, route.model, route.effort)


def plan(catalog: Catalog, request: Request) -> Plan:
    """Filter infeasible offers, then rank them deterministically."""
    _need(isinstance(catalog, Catalog) and isinstance(request, Request), "invalid routing input")
    catalog.validate()
    request.validate()
    catalog_digest = _digest(catalog.canonical())
    digest = _digest({"catalog_digest": catalog_digest, "request": request.canonical()})
    routes = []
    for row in catalog.offers:
        cost = _cost(row, request)
        if ((request.provider is not None and row.provider != request.provider)
            or (request.model is not None and row.model != request.model)
            or (request.effort is not None and row.effort != request.effort)
            or row.quality < request.min_quality
            or row.effort_rank < request.min_effort_rank
            or not set(request.capabilities).issubset(row.capabilities)
            or request.input_tokens + request.output_tokens > row.context_window
            or request.output_tokens > row.max_output_tokens
            or cost > request.budget_microusd
            or row.latency_ms > request.deadline_ms):
            continue
        identity = _digest({"plan": digest, "offer": row.canonical()})
        routes.append(Route(identity,row.provider,row.model,row.effort,row.effort_rank,
                            row.quality,cost,row.latency_ms))
    _need(bool(routes), "no offer satisfies routing constraints")
    return Plan(catalog_digest,digest,request,tuple(sorted(routes,key=lambda route:_key(route,request.objective))))


class Outcome(str, Enum):
    SUCCESS = "success"
    RETRYABLE_FAILURE = "retryable_failure"
    QUALITY_FAILURE = "quality_failure"
    TERMINAL_FAILURE = "terminal_failure"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Attempt:
    """An authoritative, terminal receipt from the runner (UNKNOWN is not terminal)."""
    route_id: str
    outcome: Outcome
    cost_microusd: Optional[int] = None
    elapsed_ms: Optional[int] = None

    def validate(self):
        _need(isinstance(self.route_id,str) and bool(re.fullmatch(r"[a-f0-9]{64}",self.route_id)),
              "invalid route receipt")
        _need(isinstance(self.outcome,Outcome), "invalid outcome")
        for value in (self.cost_microusd,self.elapsed_ms):
            if value is not None:
                _number(value,0,_MAX_NUMBER,"invalid usage receipt")

    @classmethod
    def from_dict(cls, raw):
        fields = set(cls.__dataclass_fields__)
        data = _mapping(raw, fields, {"route_id","outcome"})
        try:
            data["outcome"] = Outcome(data["outcome"])
        except (ValueError,TypeError):
            raise RoutingError("invalid outcome") from None
        result = cls(**data)
        result.validate()
        return result


def next_route(route_plan: Plan, history) -> Optional[Route]:
    """Replay receipts and choose the next route, or stop without retrying.

    History must match the deterministic sequence and belong to this exact
    plan. Reserve estimated cost/time if actual usage is absent or lower.
    A known quality failure requires strictly better quality or effort without
    lowering either, and subsequent retries cannot downgrade that floor.
    """
    _need(isinstance(route_plan,Plan) and isinstance(history,(tuple,list)), "invalid retry input")
    req = route_plan.request
    _need(len(history) <= req.max_attempts,"attempt budget exceeded")
    seen=set()
    spent=elapsed=0
    floor_quality, floor_effort = req.min_quality, req.min_effort_rank
    escalating = strict = stopped = False

    def candidate():
        if stopped or len(seen) >= req.max_attempts:
            return None
        for route in route_plan.routes:
            if (route.route_id not in seen and spent+route.estimated_cost_microusd <= req.budget_microusd
                and elapsed+route.estimated_latency_ms <= req.deadline_ms
                and route.quality >= floor_quality and route.effort_rank >= floor_effort
                and (not strict or route.quality>floor_quality or route.effort_rank>floor_effort)):
                return route
        return None

    for receipt in history:
        _need(isinstance(receipt,Attempt),"invalid receipt")
        receipt.validate()
        route = candidate()
        _need(route is not None and route.route_id == receipt.route_id,"receipt does not match planned sequence")
        seen.add(route.route_id)
        spent += max(route.estimated_cost_microusd,receipt.cost_microusd or 0)
        elapsed += max(route.estimated_latency_ms,receipt.elapsed_ms or 0)
        if receipt.outcome == Outcome.QUALITY_FAILURE:
            escalating = strict = True
        elif receipt.outcome == Outcome.RETRYABLE_FAILURE:
            strict = False
        else:
            stopped = True
        if escalating:
            floor_quality = max(floor_quality,route.quality)
            floor_effort = max(floor_effort,route.effort_rank)
    return candidate()


def _unique_pairs(pairs):
    result={}
    for key,value in pairs:
        _need(key not in result,"duplicate JSON key")
        result[key]=value
    return result


def _read_json(path):
    try:
        with Path(path).open("rb") as stream:
            raw=stream.read(_MAX_INPUT_BYTES+1)
        _need(len(raw)<=_MAX_INPUT_BYTES,"document too large")
        return json.loads(raw.decode("utf-8"),object_pairs_hook=_unique_pairs)
    except (OSError,UnicodeError,ValueError,RecursionError):
        raise RoutingError("invalid routing document") from None


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2,"error: invalid arguments\n")


def main(argv=None):
    """Offline JSON entrypoint for inspecting the selected route and retry plan."""
    parser = _Parser(description=__doc__)
    parser.add_argument("catalog")
    parser.add_argument("request")
    parser.add_argument("--history", help="JSON array of authoritative attempt receipts")
    args = parser.parse_args(argv)
    try:
        result=plan(Catalog.from_dict(_read_json(args.catalog)),Request.from_dict(_read_json(args.request)))
        raw_history=_read_json(args.history) if args.history else []
        _need(isinstance(raw_history,list) and len(raw_history)<=100,"invalid history")
        selected=next_route(result,[Attempt.from_dict(item) for item in raw_history])
        output=result.to_dict()
        output["selected_route"]=asdict(selected) if selected else None
        print(json.dumps(output,sort_keys=True,indent=2))
    except RoutingError as exc:
        print("error: "+str(exc),file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
