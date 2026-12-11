# Elvis Distributed Node Network

## Overview

Elvis is an educational distributed-systems project for a master's-level
networking and security course. It demonstrates a manager/worker architecture,
partial peer views, authenticated HTTP APIs, and dry-run order processing in an
authorized lab. It targets Linux and does not implement NAT traversal.

The project is developed in installments: node roles and basic APIs; order
receipt and authentication; peer management and worker coordination; and,
per-identity credentials. Transport protection remains future work.
See the [Project 4 design](design_docs/project4.md) for authentication and
authorization details.

## Quick start

Requirements: Python 3.11 or newer, Docker, and Docker Compose. Start and test
the six-node demonstration:

```bash
./run.sh
./scripts/test-dev.sh
```

`run.sh` automatically generates credentials in `.elvis-lab/` on first use
and reuses them on later runs. Files contain secrets, have mode `0600`, and are
ignored by Git and excluded from the Docker build context. Legacy `configs/`
files are not used or modified. Before starting the containers, `run.sh` copies
only the matching node config into each container; credentials are not baked
into the image. Docker administrators can access the copied configs.

`run.sh` builds the Linux binary, recreates and starts three managers and three
workers in the background, and waits for them to become reachable. The test assumes the
nodes are already running and verifies that every node rejects an incorrect
bearer token and accepts the operator token, then assigns one worker to each
manager, registers the managers with one another, and dispatches a dry-run
order through each manager. It waits for each worker to report completion.
Containers remain running so you can inspect their logs:

```bash
docker compose -f docker-compose-dev.yml logs --follow
docker compose -f docker-compose-dev.yml down
```

The three managers are published on loopback host ports `8081`–`8083`; the workers are
on `8084`–`8086`. To build and run only one node binary, use
`./scripts/build.sh` and then `./build/elvis-node --config <node.ini>`.

### Stu

On Stu, stop the previous deployment if present:

```bash
cd ~/www
./stop-stu.sh
```

From the local checkout, deploy the new version:

```bash
./scripts/deploy_to_stu.sh
```

Deployment starts the nodes and waits for them to become reachable. Then on
Stu, run `./test-stu.sh` to run the authentication, assignment, and order
tests against the running nodes. Run `./stop-stu.sh` when finished.
The Project 4 stop script removes the known Elvis binaries, scripts, logs,
PID files, and credentials; it removes itself too, so redeploy before testing
again. It leaves unrelated files untouched and requires Linux pidfd support.
The older Project 3 stop script only stops nodes; deployment cleans up the
old Elvis files after checking that the nodes are stopped.

## High-level architecture

```text
                       Operator / API client
                         |     |     |
                       Manager Manager Manager
                         | \   / \   / |
                    assigned workers  partial manager peers
                       /       |       \
                   Worker   Worker   Worker
```

Each manager oversees its own worker set and maintains a partial, manually
configured view of other managers. A worker records at most one manager; it
does not maintain the network-wide peer list. Managers accept orders from an
operator, select assigned workers, and forward orders to them. Workers report
processing and completion feedback to their assigned manager. Nodes own their
queues and the related state is currently in memory, so it is lost on restart.

Orders are processed in dry-run mode: `execute` and `http_request` payloads
describe work but do not run commands or send requests. The bearer
credentials identify individual senders, but HTTP is unencrypted: bearer
tokens and request data can be observed and replayed, and clients cannot
authenticate servers. A receiver also holds the tokens it validates and can
impersonate those senders. Use only an authorized, isolated lab; do not expose
these services to untrusted networks.

Each node config has `[node]` fields `type`, `id`, `ip`, `host`, `port`, and
`peer_port`; `[auth] node_token` is that node's sender secret. Workers also
have `[auth] approved_manager`. Each `[trusted:<identity>]` section contains
the identity's `role` and `token`. The generated managers trust the operator
and their assigned worker; each worker trusts the operator and its approved
manager. `.elvis-lab/operator.ini` contains only `[auth] token` for the operator.
No node receives all identities' credentials.

## API reference

All examples below use `http://localhost:8081` for Manager 1 and
`http://localhost:8084` for Worker 1. Replace the host and port for the node
you want to contact. Authenticated endpoints require:

```http
Authorization: Bearer <sender-token>
Content-Type: application/json
```

The operator uses `.elvis-lab/operator.ini`; nodes send their own `node_token`.
Authenticated identities are subject to these route policies:

| Route | Allowed sender |
|---|---|
| `GET /orders` | operator |
| `POST /orders` on a manager | operator |
| `POST /orders` on a worker | its approved and assigned manager, matching `origin_node_id` |
| `POST /peers/managers`, `POST /workers/assign`, `POST /orders/dispatch`, `GET /orders/<id>/dispatch` | operator |
| `POST /manager/claim` | approved manager, matching the claimed identity |
| `POST /orders/<id>/feedback` | assigned worker, matching `worker_id` |

### Node information

| Method and path | Auth | Purpose |
|---|---|---|
| `GET /health` | No | Liveness response: `{"status":"ok"}` |
| `GET /info` | No | This node's ID, role, address, platform, start time, and counters |
| `GET /status` | No | Manager peer and worker IPs, or a worker's assigned manager IP |

### Peers and worker assignment

Register another manager in the current manager's local peer list:

```http
POST /peers/managers
```

The same JSON shape is used when a manager claims a worker at
`POST /manager/claim`:

```json
{
  "node_id": "manager-2",
  "ip_address": "172.28.0.12",
  "node_type": "manager"
}
```

An accepted or identical registration returns `200` and
`{"status":"registered"}`. This only records the peer locally; it does not
contact the other manager or create a reciprocal link. A manager can list up
to three other managers.

Assign one or more worker IP addresses through a manager:

```http
POST /workers/assign
```

```json
{"workers":["172.28.0.14"]}
```

The manager checks each address, asks the worker to claim it, and records the
worker only after confirmation. A `200` response contains one result per
address. Result status is `accepted`, `already_assigned`, `refused`, or
`unconfirmed`; an unconfirmed response means the manager could not verify the
outcome, not necessarily that the claim failed. A worker refuses a different
manager rather than replacing its current assignment.

### Receiving and listing orders

Both managers and workers support authenticated `POST /orders` and
`GET /orders`. Submission accepts this envelope:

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

`kind` is `execute` or `http_request`. For `execute`, `payload.command` is a
non-empty string and optional `arguments` is a list of strings. For
`http_request`, `payload` contains a method (`GET`, `HEAD`, `POST`, `PUT`,
`PATCH`, `DELETE`, or `OPTIONS`) and an absolute HTTP(S) `url`; optional
`headers` is a string-to-string object and optional `body` is JSON data.
These payloads are descriptive only.

Optional `order_id` may be supplied. The receiver generates an ID otherwise,
and manages `created_at` and `status` itself. A new order returns `202` with
its ID and `pending` status. Repeating the same ID and content is idempotent;
reusing an ID with different content returns `409`. `GET /orders` returns
that node's pending and processing orders; completed orders are omitted.

### Manager order dispatch and feedback

Dispatch an order through an authenticated manager:

```http
POST /orders/dispatch
```

```json
{
  "kind": "execute",
  "payload": {"command":"echo","arguments":["hello"]},
  "target": {"type":"percentage","value":35}
}
```

`target` is either `{"type":"all"}` or
`{"type":"percentage","value":N}`, where `N` is an integer from 0 to 100.
Percentage selection rounds up to a whole worker and randomly selects from
the manager's assigned-worker snapshot. The manager sets `origin_node_id` to
its own ID. An optional `order_id` can be provided for safe retries; otherwise
the manager generates one. The `202` response contains the order ID, target,
and selected workers with their IDs, IP addresses, and delivery statuses.

Check current delivery and execution states with authenticated
`GET /orders/<order_id>/dispatch`. Worker states include `pending`,
`accepted`, `refused`, `unconfirmed`, `processing`, `completed`, and `failed`.

Workers report lifecycle changes to their assigned manager using authenticated
`POST /orders/<order_id>/feedback` with:

```json
{"worker_id":"worker-1","status":"processing"}
```

`status` is `processing`, `completed`, or `failed`. This callback is normally
sent by the worker automatically; a worker reports only orders originating
from its assigned manager.

Invalid requests return `400`; invalid bearer tokens return `401`; a trusted
identity without permission returns `403`; an endpoint requiring authentication
returns `503` if credentials are not configured. Other endpoints
may return `404` for unknown dispatches, `409` for conflicts or invalid state
transitions, and per-worker `unconfirmed` results for communication failures.
