# Project 4: Node Authentication and Authorization

## What changed and why

[Project 3](project3.md) used a shared bearer token: possession of the token
did not establish which node sent a request. Project 4 gives each node and
the operator distinct credentials and checks both identity and role. Workers
accept claims and orders only from their approved manager.

## Credentials and trust

Each node has a stable configured ID and an `[auth] node_token` it sends on
protected outgoing requests. A worker also has `[auth] approved_manager`.
Each `[trusted:<identity>]` section associates a token with an operator,
manager, or worker role. An operator uses the token in
`.elvis-lab/operator.ini` locally; the generated manager and worker
configurations each trust that operator and the corresponding worker or
manager.

The shared `order_token` and `ELVIS_ORDER_TOKEN` are no longer used for
authentication. Missing, invalid, or duplicate credentials fail closed.
Malformed or incomplete authentication configuration prevents node startup;
protected routes return `503` when authentication is not configured.

### Provisioned trust

The following shows one generated manager/worker pair. Token names are
placeholders, not actual credentials. Each node stores its own sender token
and the tokens it trusts for incoming requests.

```text
                         Lab provisioning
                                |
             +------------------+------------------+
             |                  |                  |
             v                  v                  v
   +----------------+  +-------------------+  +-------------------+
   | Operator       |  | Manager config    |  | Worker config     |
   | credential     |  |                   |  |                   |
   | operator token |  | own: manager token|  | own: worker token |
   +----------------+  | trusts: operator  |  | trusts: operator  |
                       |   and worker      |  |   and manager     |
                       |   tokens          |  |   tokens          |
                       +-------------------+  | approved: manager |
                                              |   ID              |
                                              +-------------------+
```

These are preconfigured token copies, not a runtime token exchange or an
assignment. The manager and worker use distinct tokens. An operator token is
trusted by both nodes, but authorization still depends on the route and
caller's role.

## Authorization

| Route | Authorized sender |
|---|---|
| `GET /health`, `GET /info`, `GET /status` | Public |
| `GET /orders` | Operator |
| `POST /orders` on a manager | Operator |
| `POST /orders` on a worker | Its approved and assigned manager, with matching `origin_node_id` |
| `POST /manager/claim` | The approved manager, with matching claimed identity |
| `POST /peers/managers`, `POST /workers/assign`, `POST /orders/dispatch` | Operator |
| `GET /orders/<id>/dispatch` | Operator |
| `POST /orders/<id>/feedback` | Assigned worker selected for the dispatch, with matching `worker_id` |

Invalid or missing bearer tokens return `401`; an authenticated identity
without permission receives `403`. Unknown dispatches or recipients may
return `404`. The worker claim remains atomic, and an identical retry is
idempotent. Assignment and dispatch state remain in memory; after restart,
only the configured approved manager can claim the worker again.

### Worker registration

This sequence shows an operator assigning one worker to a manager:

```text
   Operator                 Manager                    Worker
      |                        |                          |
      |-- POST /workers/assign>|                          |
      |   + operator token     |                          |
      |                        |-- authenticate operator  |
      |<-- 401 or 403 ---------|   (if unauthorized; stop)|
      |                        |                          |
      |                        |-- GET /info (no token) ->|
      |                        |<-- worker ID and info ---|
      |                        |                          |
      |                        |-- check worker ID trust  |
      |<-- 200: refused -------|   (if not trusted; stop) |
      |                        |                          |
      |                        |-- POST /manager/claim -->|
      |                        |   + manager token and ID |
      |                        |                          |-- check token,
      |                        |                          |   approved manager
      |                        |                          |   and claimed ID
      |                        |<-- claim result ---------|
      |                        |                          |
      |                        |-- record worker only     |
      |                        |   after confirmation     |
      |<-- 200: result --------|                          |
```

The worker's `/info` response is public: the manager checks its claimed ID
against its trust configuration, but that response does not authenticate
the worker. The worker authenticates the manager's claim using the manager's
bearer token. A `403` or a refused `409` claim produces a `refused` result;
an invalid-token `401`, connection failure, or other unusable response
produces `unconfirmed`. Failure to obtain usable worker information is also
`unconfirmed`. An unconfirmed result does not prove that the worker failed to
record the claim.

### Order delivery and feedback

After assignment, the successful dispatch flow uses the sender's own token
at each hop:

```text
   Operator                 Manager                    Worker
      |                        |                          |
      |  POST /orders/dispatch |                          |
      |-- operator token ----->|                          |
      |                        |-- authenticate operator  |
      |                        |   and select worker      |
      |                        |                          |
      |                        |-- POST /orders --------->|
      |                        |   + manager token and    |
      |                        |     origin_node_id       |
      |                        |                          |-- verify approved
      |                        |                          |   and assigned manager
      |                        |                          |   and origin ID
      |                        |<-- 202 accepted ---------|
      |<-- 202: delivery ------|                          |
      |       status           |                          |
      |                        |                          |
      |                        |<-------------------------|
      |                        |  POST /orders/ID/feedback|
      |                        |  + worker token, worker_id
      |                        |                          |
      |                        |-- verify worker identity,|
      |                        |   assignment and selection
      |                        |-- 200 status recorded -->|
      |                        |                          |
      |  GET /orders/ID/dispatch                          |
      |-- operator token ----->|                          |
      |<-- current status -----|                          |
```

The worker reports processing and completion (or failure) separately. A
dispatch response describes delivery, not necessarily completed work. The
operator token is not forwarded to the worker; the manager uses its own
token.

## Provisioning and deployment

Locally, run:

```bash
./run.sh
./scripts/test-dev.sh
```

`run.sh` creates the six node configurations and operator credential in
`.elvis-lab/` automatically if absent, or validates and reuses the existing
credentials. The directory is private, files have mode `0600`, and Git and
the Docker build context exclude them. Legacy `configs/` files are unused and
left untouched. `run.sh` recreates the containers, copies only the matching node
configuration into each one, starts the nodes, and waits for readiness;
`test-dev.sh` only tests the running nodes. Credentials are not baked into the
image, but Docker administrators can access the copied configurations.

On Stu, run `./stop-stu.sh` to stop the previous deployment. From the local
checkout, run `./scripts/deploy_to_stu.sh`. Deployment automatically prepares
credentials, builds the Linux binary, rewrites node addresses and ports, and
streams credentials over SSH to `~/.elvis-lab/` (directory mode `0700`, files
`0600`). The binary and scripts are copied to `~/www/`; deployment starts
the nodes and waits until they are reachable. Then on Stu run:

```bash
cd ~/www
./test-stu.sh
```

The test assumes the nodes are running, checks authentication, assigns workers,
registers managers, and dispatches dry-run orders. It can be rerun while the
managed nodes are running. Run `./stop-stu.sh` when finished to stop
and clear the deployment. The Project 4 stop script removes known Elvis PID,
log, config, binary, and script files in `~/www/` and the node credentials in
`~/.elvis-lab/`, while leaving unrelated files untouched. It removes itself, so
another test requires redeployment. Shutdown verifies process identity and
requires Linux pidfd support; it does not signal unverified processes.

An already-deployed Project 3 stop script only stops its nodes. The new
deployment removes its old Elvis PID, log, and config files after checking
that the nodes are stopped.

The nodes bind to distinct loopback addresses using manager ports
`8081`–`8083` and worker ports `8084`–`8086`. All Stu nodes run under the same
Unix account, so file permissions do not isolate their credentials from one another.
Both the Stu and development demos check each node with an incorrect bearer
token (expecting `401`) and the operator token (expecting `200`).

For current request formats and examples, see the
[README API reference](../README.md#api-reference).

## Security limitations

HTTP is plaintext: tokens and request data can be observed and replayed, and
clients cannot authenticate servers. Receivers possess the tokens they
validate and can impersonate those senders. Loopback binding limits network
exposure but does not isolate other local processes. Use only in an authorized,
isolated lab; encrypted transport remains future work.
