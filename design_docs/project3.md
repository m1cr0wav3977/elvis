# Project 3: Managers, Workers, and Distributed Orders

## What changed and why

Earlier versions defined manager and worker roles and gave each node a local
order queue, but did not coordinate worker ownership or distribute manager
orders to workers. Project 3 adds that coordination. An operator can register
known managers, assign workers through an authenticated claim, and submit an
order to a manager for delivery to selected workers. Workers report their
processing lifecycle to their manager.

The design keeps network knowledge intentionally local. A manager tracks the
workers it directly oversees and a limited set of other managers. A worker
tracks one assigned manager. Peer records contain node IDs, IP addresses, and
roles; they do not hold live node objects. Manager peer links are explicitly
registered and are not automatically reciprocal.

For now, these requests are open and do not have any real authentication or 
authorization checks. Project 4 will ensure workers can only accept orders from
their manager and traffic between nodes will be secured.

## Architecture and order flow

```text
                  Operator
                     |
                     v
             +---------------+
             |    Manager    |<------> partial view of other managers
             | order +       |
             | dispatch state|
             +-------+-------+
                     | assigns, forwards orders
                     v
             +---------------+
             |    Worker     |
             | one manager   |
             +-------+-------+
                     |
                     +-------- status feedback to that manager
```

The operator submits orders to a manager. The manager validates and stores the
order in its own queue, snapshots the assigned workers selected by the target
(`all` or a percentage), and forwards the same order ID to each selected
worker. The manager retains per-worker delivery and execution state separately
from its local order queue. Workers process their local queues and report
`processing` and `completed` status to the manager that assigned them. The
feedback API also accepts a `failed` state. Retries reuse an order's saved
recipient selection and identical order content is handled idempotently.

Order payloads remain descriptive. The processor logs dry-run activity and
does not execute system commands or send HTTP requests. Queues and dispatch
records are in memory and disappear when a node restarts. The shared lab token
authenticates possession of a common secret, not a manager's unique identity;
the design is for an isolated lab and currently does not encrypt HTTP traffic.

## Classes supporting the architecture

`Node` remains the common base class. It provides shared HTTP routes, node
identity and status information, token validation, an `OrderQueue`, and the
dry-run processing cycle. `Manager` and `Worker` extend it with role-specific
peer state and routes.

| Class | Responsibility in the design |
|---|---|
| `Peer` | Validated immutable record of a peer's node ID, IP address, and role |
| `PeerList` | Common inspection interface for local peer state |
| `ManagerPeerList` | Separate collections for up to three peer managers and this manager's workers |
| `WorkerPeerList` | Records at most one manager; claims are atomic and do not replace a different manager |
| `OrderQueue` | Tracks a node's accepted orders and local lifecycle |
| `WorkerSelection` | Represents all-workers or percentage-based recipient selection |
| `OrderDispatch` | Snapshots a manager's selected recipients and their individual states |
| `OrderDispatchQueue` | Stores and updates manager dispatch records by order ID |
| `Manager` | Handles operator-facing registration, assignment, dispatch, status queries, and feedback |
| `Worker` | Accepts manager claims and orders, performs dry-run processing, and reports status |

These role-specific components keep the common node behavior in `Node` while
putting ownership and dispatch policy at the manager layer. Peer-list getters
return snapshots, and updates pass through validation so callers cannot mutate
internal collections by editing a returned list. A worker claim operation is
locked so concurrent managers cannot both claim an unassigned worker.

## Distributed behavior and limitations

Manager peer registration changes only the manager receiving the request.
Operators must register both ends separately if they want a bidirectional
link. A manager can know at most three other managers. Workers
belong to one manager, and a manager records a worker only after the worker
confirms the claim.

Assignment and dispatch involve multiple HTTP operations and are not atomic
across nodes. Communication failures can therefore leave a result
`unconfirmed`; that status does not prove whether the remote operation took
effect. Safe retries, dispatch status queries, and node logs support
operator-driven reconciliation. Persistence, authenticated per-node identity,
encrypted transport, automatic discovery, and automatic topology repair remain
future work.

## Stu deployment and test

The Stu deployment script builds the Linux binary and generates six INI files:
three managers and three workers. Each manager is configured for its assigned
worker, and each worker can contact its manager for status feedback. The
script reads the shared token from `configs/manager1.ini` and writes it into
the generated node configs. It starts six processes on ports `8081`–`8086`
without stopping previous ones; those ports must be free before deployment.
Logs are written to `~/www/manager1.log`, `manager2.log`, `manager3.log`,
`worker1.log`, `worker2.log`, and `worker3.log`.

The deployment script does not stop existing nodes automatically. Stop any
previous processes manually before redeployment; deployment fails if one of
the required ports is already occupied. Public Stu URLs depend on the server's
port or reverse-proxy setup, so configure routing for peer-to-peer calls and
for API access from the test client.

Set `ELVIS_MANAGER1_URL`, `ELVIS_MANAGER2_URL`, `ELVIS_MANAGER3_URL`,
`ELVIS_WORKER1_URL`, `ELVIS_WORKER2_URL`, and `ELVIS_WORKER3_URL` on the test
client to the six reachable API URLs. Run `bash scripts/test-stu.sh` from the
local project checkout; it reads the local INIs for the shared token and
executes the demonstration: assign one worker to each manager, register each
manager with the other two, dispatch one dry-run order per manager, and wait
for worker completion feedback. See the [README API reference](../README.md#api-reference)
for request formats, authentication, and response details.

### Trying an individual route

Use the public URL configured for the node you want to test. `GET /health`
and `GET /info` do not require authentication. Protected routes require the
shared token in an HTTP Bearer header. Load the token from the local manager
INI without printing it, then use the variable in `curl`:

```bash
export ELVIS_ORDER_TOKEN="$(
  python3 -c 'import configparser; c=configparser.ConfigParser(); c.read("configs/manager1.ini"); print(c.get("auth", "order_token"))'
)"
export MANAGER1_URL='https://<stu-host>/<manager-1-route>'

curl "$MANAGER1_URL/health"
curl -H "Authorization: Bearer ${ELVIS_ORDER_TOKEN}" "$MANAGER1_URL/status"
```

For example, submit a dry-run order to a manager:

```bash
curl -X POST "$MANAGER1_URL/orders/dispatch" \
  -H "Authorization: Bearer ${ELVIS_ORDER_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"kind":"execute","payload":{"command":"echo","arguments":["hello"]},"target":{"type":"all"}}'
```

A `401` usually means the header or token is wrong; `503` means that
node has no token configured. Deployment-specific public routes may require
proxy paths and may not map directly to the node's internal port.
