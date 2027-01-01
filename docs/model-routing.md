# Model routing (schema 1)

The router is a standalone, deterministic policy module for coordinator and
runner integrations. It makes no calls to a model provider and performs no
credential or model discovery. Supply a catalog of **authorized** offers from
your runner, with one entry per provider/model/effort combination. The
example prices, names, context limits, quality ranks and latency values are
synthetic; replace them with verified data for your own provider.

## Preview a route from a local catalog

From the repository or an installed wheel:

```sh
python3 -m agentos.routing examples/routing-catalog.json examples/routing-request.json
```

The JSON output includes a versioned catalog digest, plan digest, all feasible
routes in deterministic order, and `selected_route`. A coordinator should
persist the plan, pass the selected provider/model/effort to its runner, and
record an authoritative execution receipt before considering another attempt.
No network call or model execution occurs here.

Supply an opaque, stable request ID unique to the logical task and attempt generation (not a user prompt or secret); use a new ID when the generation changes. Then supply all hard limits upfront: capabilities (labels agreed between adapters
and tasks), input and output token bounds, overall budget in millionths of a US
dollar (microdollars), overall deadline in milliseconds, maximum attempts,
minimum quality/effort ranks, and optional explicit provider/model/effort.
Objective `economy` ranks by estimated cost first; `speed` by estimated latency;
`quality` by quality and effort first. An explicit model requires its provider.
A request that has no feasible authorized offer fails instead of silently
downgrading. Cost estimates round up and use integer arithmetic; input plus
output must fit the offer's context, and output must fit its output limit.
Prices are in microdollars **per million tokens**, not per token. The catalog
estimates latency per attempt; neither estimated prices nor latency are an SLA
or billing guarantee.

## Runtime integration

```python
from agentos.routing import Catalog, Request, Outcome, Attempt, plan, next_route

# catalog_data and request_data: schema-v1 JSON-compatible dictionaries
routing_plan = plan(Catalog.from_dict(catalog_data), Request.from_dict(request_data))
route = next_route(routing_plan, [])
# The runner must execute route separately and return a durable receipt.
# Only after confirmed terminal retryable failure:
retry = next_route(routing_plan, [
    Attempt(route.route_id, Outcome.RETRYABLE_FAILURE, cost_microusd=3, elapsed_ms=300)
])
```

A JSON array of corresponding receipts can also be supplied with
`--history history.json` on the offline entrypoint. In code, use
`Outcome.SUCCESS`, `TERMINAL_FAILURE`, `RETRYABLE_FAILURE`, `QUALITY_FAILURE`
or `UNKNOWN`. A timeout with an ambiguous external effect is `UNKNOWN`, never
a retryable failure. Unknown, terminal failure and success stop automatic
retry; verified retryable failures may select another offer within the
remaining attempt, cost and deadline budgets. Quality failures require a
strictly better quality or effort rank without downgrading either, and later
retries cannot downgrade the achieved floor. No route is repeated. For
budget accounting, actual cost or elapsed time may increase the reservation;
missing or lower usage does not release the reserved amount.

The route IDs are bound to the exact catalog and request digest, including its task-generation identity. Receipt
history must match the deterministic sequence without duplication or a
stale plan. This guards the policy against malformed history, but does not
authenticate execution receipts or make external operations idempotent.
A durable coordinator must authenticate, persist, deduplicate and fence
receipts; enforce cancellation and hard limits in its actual runner; and
reconcile uncertain effects before authorizing a retry. Policy estimates
cannot enforce provider billing. The router does not claim that a finished
model call can be resumed on another model.
