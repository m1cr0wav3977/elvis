# Elvis Distributed Node Network

## Overview

Elvis is an educational peer-to-peer node network developed for a master's-level
CS610 Networking and Security course. The project demonstrates how nodes
communicate and coordinate in a distributed system, with a manager/worker
architecture and partial peer views. Its focus is on benign networking
demonstrations and defensive research.

The project will be submitted in 4 installments:

1. Project design and base classes. Establish what makes a "node" and differentiate between manager and worker nodes. Make and deploy a POC that shows the nodes run and respond to HTTP requests with basic information.

2. Node communication. Have nodes be able to receive and action orders. Need authentication mechanism.

3. Peer list structure and methods - how do you prevent each node from having a list of all other nodes? How do you keep track of how many nodes you have? Establish precedence between manager and worker nodes.

4. Secure node communications. Replace the shared lab secret with per-node
credentials so nodes can authenticate manager identities during inter-cluster
communication and worker assignment. Protect traffic against unauthorized
access and modification.

This project will not workaround NAT and will assume that all nodes are available publicly. The output is a Linux binary, no Windows compatibility. 


## Quick start

Requirements: Python 3.11 or newer, Docker, and Docker Compose.

Build the node and start the three-node Docker demo:

```bash
./run.sh
```

The demo uses one shared order token for all nodes. If `ELVIS_ORDER_TOKEN` is
unset or empty, `run.sh` generates a random token and prints it so you can use
it in local API tests. Treat this generated token as a local-testing
convenience, not a production secret. To use your own token for repeatable
testing, set the environment variable before launching:

```bash
export ELVIS_ORDER_TOKEN='your-lab-shared-secret'
./run.sh
```

For a standalone node, the same secret can be set as `order_token` in that
node's `[auth]` config section instead. When both are set, a non-empty
`ELVIS_ORDER_TOKEN` takes precedence. Keep real secrets out of committed config
files and source control.

Build and run only the standalone binary:

```bash
./scripts/build.sh
./build/elvis-node
```

### API usage

The application listens on port `8080` inside each container. The Docker demo
publishes the manager at host port `8081` and its two workers at host ports
`8082` and `8083`. Every node exposes `GET /health` and `GET /info`. Manager
and worker nodes also expose `GET /status`, which adds their peer tables to the
base node info. Nodes accept `POST /orders`; each receiving node must have an
`[auth] order_token` configured or `ELVIS_ORDER_TOKEN` set in its environment.
Both `GET /orders` and `POST /orders` require the shared bearer token. The
POST endpoint validates and enqueues an order; each node automatically drains
its local queue every 60 seconds in dry-run mode through
`Node.process_pending_orders()`.

Peer lists currently start empty. Workers expose `POST /manager/claim` to
record an assigned manager. Managers expose `POST /workers/assign` to submit
one or more worker IP addresses for assignment. The manager checks each
worker's `/info` endpoint, requests its claim independently, and records the
worker locally only after the worker confirms acceptance or an existing
assignment to that manager. Individual results are `accepted`,
`already_assigned`, `refused`, or `unconfirmed`; an unconfirmed result does
not mean the worker refused, and the same request can be retried safely.
Existing `[peers]` configuration is no longer used.

Managers expose authenticated `POST /orders/dispatch`. Its request includes
`kind`, `payload`, and a `target` selection: `{"type":"all"}` or
`{"type":"percentage","value":35}`. Percentage values are integers from 0 to
100; selection rounds up to the nearest whole worker, so 0% selects none.
Percentage targeting selects workers randomly from a snapshot of the
manager's registered workers. The manager stores the selected worker records
and their delivery states separately from its own order queue. The manager
sets itself as the order origin and forwards the same order ID to each
selected worker. The response includes the order ID and per-worker ID, IP
address, and status. Query current results with authenticated
`GET /orders/<order_id>/dispatch`.

Workers report `processing` and `completed` lifecycle changes to the manager
through authenticated `POST /orders/<order_id>/feedback`. A worker sends
feedback only for orders whose origin matches its assigned manager. This
project still processes orders in dry-run mode; `completed` means the
simulated processing cycle finished, not that a system command was executed.
Identical `POST /orders` retries return the existing order status without
enqueueing duplicate work; reusing an order ID for different content returns
`409`. These queues and dispatch records are in-memory and do not survive
restarts.

The manager contacts workers and workers call back to managers using
`[node] peer_port` when configured; it defaults to `[node] port`, then `8080`.
Use an address and port reachable from the peer node, and keep the shared-token
HTTP traffic within the authorized isolated lab.

The manager assignment request body contains a non-empty `workers` array of
worker IP addresses. Each result in the `results` array contains that address
and its status. Invalid input returns `400`, invalid authorization returns
`401`, and a missing configured token returns `503`. The manager contacts each
worker over HTTP using the port configured in its own `[node]` section
(default `8080`); keep this operation within the authorized isolated lab.

The worker claim endpoint uses the same shared bearer token as orders. Its
JSON body has exactly `node_id`, `ip_address`, and `node_type` (which must be
`"manager"`). It returns HTTP `200` with `"status": "accepted"` or
`"already_assigned"`, HTTP `409` with `"status": "refused"` for a different
manager, and HTTP `409` with an error for conflicting data for the same ID.
Invalid input returns `400`, invalid authorization returns `401`, and a missing
configured token returns `503`. The token identifies a trusted lab participant,
not an individual manager; use only in the isolated lab.

Managers also expose `POST /peers/managers` for the operator to register one
known manager locally using the same token and peer JSON shape. A successful
addition or identical retry returns `200` with `"status": "registered"`.
Invalid input returns `400`; adding a fourth manager, the manager itself, or
conflicting data for an existing ID returns `409`. Authentication failures
return `401`, or `503` if the token is not configured. This does not contact
the other manager or automatically establish a reciprocal relationship.

```bash
# Base info shared by all nodes
curl http://localhost:8081/health
curl http://localhost:8081/info

# Manager node: node info + known peer managers + overseen workers
curl http://localhost:8081/status

# Assign both demo workers through the demo manager
curl -X POST http://localhost:8081/workers/assign \
  -H "Authorization: <configured-token>" \
  -H "Content-Type: application/json" \
  -d '{"workers":["172.28.0.12","172.28.0.13"]}'

# Dispatch a dry-run order to 50% of the manager's assigned workers
curl -X POST http://localhost:8081/orders/dispatch \
  -H "Authorization: <configured-token>" \
  -H "Content-Type: application/json" \
  -d '{"kind":"execute","payload":{"command":"echo","arguments":["hello"]},"target":{"type":"percentage","value":50}}'

# Worker node: node info + overseeing manager's IP
curl http://localhost:8082/status

# Active local orders (requires the configured bearer token)
curl -H "Authorization: Bearer $ELVIS_ORDER_TOKEN" http://localhost:8082/orders

# Submit a sample order once [auth] order_token is configured on the worker
curl -X POST http://localhost:8082/orders \
  -H "Authorization: Bearer YOUR_SHARED_ORDER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"origin_node_id":"manager-1","kind":"execute","payload":{"command":"echo","arguments":["hello"]}}'
```

`GET /orders` is available on managers and workers. It requires the same
bearer token as `POST /orders` and returns that node's pending and processing
orders; completed orders are omitted.

#### `POST /orders` JSON structure

Every request uses this top-level shape. `origin_node_id`, `kind`, and
`payload` are required. `order_id` is optional and is generated by the
receiving node if omitted. The receiver sets the order's creation time and
status; clients must not send those fields. Include the configured bearer token
in the `Authorization` header.

```json
{
  "origin_node_id": "manager-1",
  "kind": "execute",
  "payload": {
    "command": "echo",
    "arguments": ["hello"]
  }
}
```

For `kind: "execute"`, `payload.command` is a non-empty command name and
`payload.arguments` is an optional list of strings. These fields describe a
system command only; the current implementation does not execute it.

For `kind: "http_request"`, provide an HTTP method and absolute HTTP(S) URL.
`method` must be one of `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, or
`OPTIONS`. Headers and JSON body are optional:

```json
{
  "origin_node_id": "manager-1",
  "kind": "http_request",
  "payload": {
    "method": "GET",
    "url": "https://example.invalid/health",
    "headers": {
      "Accept": "application/json"
    }
  }
}
```

The current implementation does not send this request. A successful enqueue
returns HTTP `202` with the generated or supplied order ID and `"status":
"pending"`.

To smoke-test the API on all three Compose nodes, start the demo with a shared
token in the environment:

```bash
export ELVIS_ORDER_TOKEN='the-same-secret-configured-for-node1'
./run.sh
```

In another terminal, export the same token and run:

```bash
export ELVIS_ORDER_TOKEN='the-same-secret-configured-for-node1'
bash scripts/test.sh
unset ELVIS_ORDER_TOKEN
```

To smoke-test a standalone manager listening on `localhost:8080`, set the
same configured token and run:

```bash
export ELVIS_ORDER_TOKEN='the-manager-order-token'
bash scripts/test_local_manager.sh
unset ELVIS_ORDER_TOKEN
```

Set `ELVIS_MANAGER_URL` to target a different manager URL.

The script displays each request and its response body, HTTP status, and curl
exit status. It submits a uniquely identified order to each node and then
requests each node's active queue; it does not assert response contents or
explicitly trigger processing. A scheduled processing cycle may run while the
script is executing. It requires `curl` and Bash. Set
`ELVIS_MANAGER_URL`, `ELVIS_WORKER1_URL`, or `ELVIS_WORKER2_URL` to override
the corresponding localhost URL. Do not commit the secret in a config file or
source code. The demo configuration files are copied into the container image
during build; rebuild the image after editing them.
