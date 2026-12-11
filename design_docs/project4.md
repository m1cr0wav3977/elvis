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
