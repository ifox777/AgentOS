import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from agentos.routing import (
    Attempt, Catalog, Offer, Outcome, Request, RoutingError,
    plan, next_route, main,
)


def offer(provider="example", model="small", **changes):
    values = dict(
        provider=provider, model=model, effort="standard", effort_rank=1,
        quality=1, capabilities=("text",), context_window=8000,
        max_output_tokens=2000, input_price_microusd_per_million=1000,
        output_price_microusd_per_million=2000, latency_ms=20,
    )
    values.update(changes)
    return Offer(**values)


def request(**changes):
    values = dict(
        request_id="synthetic-task:1", capabilities=("text",), input_tokens=1000, output_tokens=500,
        budget_microusd=100, deadline_ms=1000, max_attempts=3,
    )
    values.update(changes)
    return Request(**values)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.small = offer()
        self.fast = offer(model="fast", input_price_microusd_per_million=2000, latency_ms=10)
        self.deep = offer(provider="alternate", model="deep", effort="deep",
                          effort_rank=3, quality=3, capabilities=("text", "review"),
                          input_price_microusd_per_million=5000, latency_ms=100)
        self.catalog = Catalog((self.deep, self.fast, self.small))

    def test_selects_by_objective_and_context(self):
        self.assertEqual(plan(self.catalog, request()).routes[0].model, "small")
        self.assertEqual(plan(self.catalog, request(objective="speed")).routes[0].model, "fast")
        self.assertEqual(plan(self.catalog, request(objective="quality")).routes[0].model, "deep")
        self.assertEqual(plan(self.catalog, request(capabilities=("review",))).routes[0].model, "deep")
        self.assertEqual(plan(self.catalog, request(min_effort_rank=2)).routes[0].model, "deep")
        for kwargs in ({"input_tokens":8000}, {"output_tokens":2001},
                       {"capabilities":("vision",)}, {"deadline_ms":5},
                       {"min_quality":4}, {"budget_microusd":1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(RoutingError):
                plan(self.catalog, request(**kwargs))

    def test_explicit_selection_must_be_feasible(self):
        self.assertEqual(plan(self.catalog, request(provider="alternate", model="deep")).routes[0].provider,
                         "alternate")
        for kwargs in ({"provider":"unknown"}, {"provider":"example", "model":"unknown"},
                       {"model":"small"}, {"provider":"example", "model":"small", "min_effort_rank":3},
                       {"provider":"example", "effort":"unknown"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(RoutingError):
                plan(self.catalog, request(**kwargs))

    def test_rounding_budget_and_deterministic_digest(self):
        p = plan(self.catalog, request(input_tokens=1, output_tokens=1))
        self.assertEqual(p.routes[0].estimated_cost_microusd, 1)
        self.assertEqual(p, plan(Catalog(tuple(reversed(self.catalog.offers))),
                                 request(input_tokens=1, output_tokens=1)))
        self.assertNotEqual(p.digest, plan(self.catalog, request(input_tokens=2, output_tokens=1)).digest)
        self.assertNotEqual(p.catalog_digest, plan(Catalog((self.small,)), request()).catalog_digest)
        raw = p.to_dict()
        self.assertEqual(raw["schema_version"], 1)
        self.assertEqual(raw["routes"][0]["provider"], "example")

    def test_quality_retry_escalates_and_never_repeats(self):
        p = plan(self.catalog, request())
        first = next_route(p, [])
        self.assertEqual(first.model, "small")
        h = [Attempt(first.route_id, Outcome.QUALITY_FAILURE)]
        self.assertEqual(next_route(p, h).model, "deep")
        h.append(Attempt(next_route(p, h).route_id, Outcome.RETRYABLE_FAILURE))
        self.assertIsNone(next_route(p, h))

    def test_retries_observe_terminal_and_unknown(self):
        p = plan(self.catalog, request())
        first = next_route(p, [])
        for outcome in (Outcome.SUCCESS, Outcome.TERMINAL_FAILURE, Outcome.UNKNOWN):
            self.assertIsNone(next_route(p, [Attempt(first.route_id, outcome)]))
        self.assertEqual(next_route(p,[Attempt(first.route_id, Outcome.RETRYABLE_FAILURE)]).model,"fast")

    def test_retry_respects_budget_deadline_and_attempts(self):
        p = plan(self.catalog, request(budget_microusd=5, deadline_ms=25))
        first = next_route(p, [])
        self.assertIsNone(next_route(p, [Attempt(first.route_id, Outcome.RETRYABLE_FAILURE)]))
        p = plan(self.catalog, request(budget_microusd=5))
        first = next_route(p, [])
        self.assertIsNone(next_route(p, [Attempt(first.route_id, Outcome.RETRYABLE_FAILURE, cost_microusd=5)]))
        p = plan(self.catalog, request(max_attempts=1))
        first = next_route(p, [])
        self.assertIsNone(next_route(p,[Attempt(first.route_id, Outcome.RETRYABLE_FAILURE)]))

    def test_history_is_fenced_to_deterministic_sequence(self):
        p = plan(self.catalog, request())
        first = next_route(p, [])
        with self.assertRaises(RoutingError):
            next_route(p,[Attempt(p.routes[1].route_id, Outcome.RETRYABLE_FAILURE)])
        with self.assertRaises(RoutingError):
            next_route(p,[Attempt(first.route_id, Outcome.UNKNOWN),
                          Attempt(p.routes[1].route_id, Outcome.RETRYABLE_FAILURE)])
        with self.assertRaises(RoutingError):
            next_route(p,[Attempt(first.route_id, Outcome.RETRYABLE_FAILURE),
                          Attempt(first.route_id, Outcome.RETRYABLE_FAILURE)])
        # A stale offer identity from a different catalog cannot authorize a retry.
        with self.assertRaises(RoutingError):
            next_route(p,[Attempt(plan(Catalog((self.small,)),request()).routes[0].route_id,
                                  Outcome.RETRYABLE_FAILURE)])

    def test_request_identity_fences_other_tasks_and_generations(self):
        first=plan(self.catalog,request(request_id="synthetic-task:1"))
        another=plan(self.catalog,request(request_id="synthetic-task:2"))
        self.assertNotEqual(first.digest,another.digest)
        with self.assertRaises(RoutingError):
            next_route(another,[Attempt(first.routes[0].route_id,Outcome.RETRYABLE_FAILURE)])

    def test_rejects_bad_schema_and_types(self):
        for changes in ({"input_tokens":True}, {"input_tokens":-1}, {"output_tokens":0},
                        {"budget_microusd":-1}, {"deadline_ms":0}, {"max_attempts":0},
                        {"max_attempts":101}, {"objective":"arbitrary"}, {"request_id":""},
                        {"capabilities":("text","text")}, {"capabilities":"text"}):
            with self.subTest(changes=changes), self.assertRaises(RoutingError):
                plan(self.catalog,request(**changes))
        with self.assertRaises(RoutingError):
            plan(Catalog((self.small,self.small)),request())
        with self.assertRaises(RoutingError):
            plan(Catalog((offer(latency_ms=0),)),request())
        with self.assertRaises(RoutingError):
            plan(Catalog((offer(input_price_microusd_per_million=-1),)),request())
        with self.assertRaises(RoutingError):
            Catalog.from_dict({"schema_version":2,"offers":[]})
        with self.assertRaises(RoutingError):
            Catalog.from_dict({"schema_version":1,"offers":[],"unknown":True})
        with self.assertRaises(RoutingError):
            Request.from_dict({"input_tokens":1,"unknown":True})

    def test_cli_examples_and_duplicate_json_key(self):
        root=Path(__file__).resolve().parents[1]
        out=io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main([str(root/"examples/routing-catalog.json"),
                                   str(root/"examples/routing-request.json")]),0)
        self.assertEqual(json.loads(out.getvalue())["selected_route"]["model"],"fast")
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"request.json"
            p.write_text('{"schema_version":1,"schema_version":1}',encoding="utf-8")
            err=io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(main([str(root/"examples/routing-catalog.json"),str(p)]),2)
                p.write_text(json.dumps({"schema_version":1,"unexpected":"ROUTING_PRIVATE_SYNTHETIC_71642"}),encoding="utf-8")
                self.assertEqual(main([str(root/"examples/routing-catalog.json"),str(p)]),2)
            self.assertNotIn("ROUTING_PRIVATE_SYNTHETIC_71642",err.getvalue())
            self.assertNotIn(str(p),err.getvalue())

if __name__ == "__main__":
    unittest.main()
