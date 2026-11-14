# Project 3 Design

## Scope

Project 3 will introduce peer-list objects for the existing manager/worker
architecture. Operators will configure manager peers manually and submit
workers to managers for assignment. A worker may have only one manager; a
manager may know up to three other managers and oversee any number of workers,
subject to available resources.

This is a design for an authorized, isolated lab. Automatic discovery, topology
negotiation, and automatic repair of disconnected groups are out of scope.

Manager and worker nodes now start with empty peer-list objects. Read
and mutation operations are implemented and the existing status response
shapes are preserved. The legacy manager and worker attributes are read-only
snapshots; mutating a returned list does not update the peer list.
Workers expose an authenticated `POST /manager/claim` route using the existing
claim operation. Managers expose `POST /peers/managers` to register a peer
manager locally and `POST /workers/assign` to request claims from workers.
Confirmed workers are added to the manager's local peer list.
Peer membership is not read from configuration or persisted across restarts.

## Peer-list objects

Nodes retain their existing class hierarchy: `Manager` and `Worker` extend
`Node`. Each owns a peer-list object appropriate to its role:

```text
Node
  +-- Manager  -- owns --> ManagerPeerList
  +-- Worker   -- owns --> WorkerPeerList

PeerList
  +-- ManagerPeerList
  +-- WorkerPeerList
```

`PeerList` defines the common inspection interface. The role-specific
subclasses enforce their own rules. A peer list represents local state; it
does not itself send network requests.

### ManagerPeerList

Keep separate collections for known peer managers and directly overseen
workers. Operations include:

- `add_manager`, `remove_manager`, and `get_managers`.
- `add_worker`, `remove_worker`, and `get_workers`.
- Local counts of known managers and overseen workers.

A fourth distinct manager is rejected explicitly rather than silently
discarded or replacing an existing peer. Adding an identical record is a
no-op, including when the manager limit is reached; a different record with
the same node ID raises `ValueError`. Removing a missing ID raises `KeyError`.
Manager peers are other nodes, not the manager itself.
Workers in this list are this manager's own workers, not those overseen by
peer managers.

### WorkerPeerList

Store zero or one manager and no worker peers. Operations include
`get_manager`, `set_manager`, and `clear_manager`. An unassigned worker is
valid during initialization or reassignment.

The local setter explicitly replaces the current value, while the separate
locked claim operation never overwrites a different existing manager. An
identical repeat claim reports `already_assigned`; a claim with the same ID
but conflicting peer data raises `ValueError`. Clearing an already empty
assignment is a no-op. Reassignment requires an
explicit operator-controlled process; its network protocol is not yet
specified.

### Access and validation

Getters return immutable snapshots or copies rather than exposing mutable
internal collections. Changes go through methods that enforce the relevant
role and capacity rules. If bulk setters are provided, they validate the
entire input before changing local state.

Each immutable `Peer` record holds a node ID, IP address, and role without
holding a running `Node` object. Peer lists deduplicate identical
records by node ID and reject conflicting records with the same ID. Peer
roles are checked against the list in which they are stored. IP addresses
are validated and normalized; different IDs can share an IP in future
deployments. The current manager self-check uses its configured IP, which
assumes unique addresses in this lab. A non-empty configured manager IP must
be a valid IP address and is normalized for this comparison.

Node IDs remain strings for compatibility: configured IDs are not required
to be GUIDs, and automatically generated GUIDs change on restart. Stable
identity persistence remains to be designed. An address or claimed ID alone
is not authenticated identity; project 4 can associate a verified credential
with a peer without placing private keys or shared secrets in the record.

## Manual manager topology

The operator can manually set up to three other managers for each manager
through the local API, rather than a configuration file. Three
neighbors give the operator more options for redundant links, but the limit
does not guarantee connectivity or prevent isolated clusters. For a simple
bidirectional topology, configure each relationship on both managers; a
local update does not automatically update the other manager.

The operator can register one manager at a time with `POST /peers/managers`,
using the shared token and the same peer JSON fields as worker claims. A valid
new or identical existing peer returns `200` and `{"status": "registered"}`.
Invalid input returns `400`; a self-reference, conflicting ID, or fourth
manager returns `409`. Invalid authorization returns `401`, and a missing
token returns `503`. This route only updates local state; it makes no request
to the peer.

Partial knowledge is not a guarantee that no manager knows the whole network:
in a small deployment a manager may know all other managers. Larger
deployments still require deliberate topology planning.

## Worker assignment

The operator submits a list of one or more worker addresses to a manager. The
manager requests assignment from each worker, independently:

1. If a worker has no manager, it records the requesting manager and accepts.
2. If it already has that same manager, it confirms the existing assignment.
3. If it has a different manager, it refuses without changing its assignment.
4. The manager adds the worker to its own list only after confirmed acceptance
   or confirmation that the same assignment already exists.

The operator receives a separate result for each worker: accepted, already
assigned to this manager, refused, or unconfirmed because no reliable reply
was received. A retry of the same claim is safe and does not create duplicate
entries. An unconfirmed result is not proof of either acceptance or refusal:
the worker may have accepted before its reply was lost.

The worker's check and claim must be one protected operation so two concurrent
managers cannot both successfully claim an unassigned worker. The worker's `POST /manager/claim` accepts exactly `node_id`, `ip_address`,
and `node_type` fields (the role must be `manager`) with the shared bearer
token. It returns `200` for `accepted` or `already_assigned`, `409` for
`refused` or conflicting data, `400` for invalid input, `401` for invalid
authorization, and `503` if no token is configured. The manager-side HTTP
route independently requests each worker claim, records only confirmed
assignments, and returns a per-worker result. The request accepts a non-empty
list of worker IP addresses; the worker's `/info` response provides the worker
ID used in the manager's peer list.

## Order dispatch planning

Managers expose authenticated `POST /orders/dispatch` for forwarding orders
to selected workers. Its request includes `kind`, `payload`, and a `target`
field:

```json
{"type": "all"}
```

or:

```json
{"type": "percentage", "value": 35}
```

Percentages are integer values from 0 to 100. Selection uses the ceiling of
the requested percentage of the registered-worker count, so 0% selects no
workers and any positive percentage selects at least one when workers are
available. Percentage selection is random. The selected `Peer` records,
including worker node IDs and contact addresses, are snapshotted before
forwarding so later membership changes do not alter a dispatch's recipients.
The manager sets itself as the order origin. It stores the order in its own
queue and keeps separate in-memory dispatch records keyed by order ID. It
forwards the order with the same ID to each selected worker and returns each
worker's ID, address, and delivery status. Retrying the same dispatch uses the
stored recipients, not a new random selection. A conflicting order or target
for an already-used order ID is rejected.

The manager exposes authenticated `GET /orders/<order_id>/dispatch` for
current per-worker results and accepts authenticated worker feedback at
`POST /orders/<order_id>/feedback`. Feedback includes the worker node ID and
one of `processing`, `completed`, or `failed`. The manager only updates
workers selected for that dispatch and rejects invalid state transitions.
Workers report lifecycle changes only when the order origin matches their
assigned manager. The worker's `POST /orders` endpoint treats identical order
retries idempotently and rejects conflicting reuse of an order ID.

The dispatch status model includes `pending`, `accepted`, `refused`,
`unconfirmed`, `processing`, `completed`, and `failed` states. Orders remain
dry-run only: `completed` means the worker completed its simulated processing
cycle, not that it executed an operating-system command. The manager's order
queue and dispatch records, and workers' order queues, are in-memory and are
lost on restart.

Updates to two nodes are not atomic. Timeouts, failures, or restarts can leave
the lists inconsistent; a safe retry and an operator-visible status check can
help reconcile them. Persistence and a complete reassignment or recovery
protocol remain design decisions.

## Authentication and lab boundaries

For project 3, use the existing single shared lab secret to protect
operator-facing and node-to-node assignment operations. A shared secret
establishes possession of the secret, not the identity or role of the
requesting node. Consequently, a participant with the secret can impersonate
a manager; comparing a supplied manager ID or address does not solve this.
This is a deliberate limitation for an isolated, trusted lab.

The existing HTTP service does not encrypt the token or traffic in transit.
Keep this design within an authorized isolated environment. Project 4 will
address per-node credentials and protection of inter-cluster and assignment
communications.

## Counts, compatibility, and testing

Each peer list can provide local counts. Summing manager peer counts does not
give a reliable global node count: neighbors can overlap, some may be unknown,
and observations may be stale. An exact lab count could instead come from a
separate operator-controlled inventory of unique node IDs; a distributed
aggregate should be described as an estimate unless completeness and
deduplication are established.

`/status` exposes manager and worker peer information, retaining the existing
response shapes. The demo nodes start with empty lists; operators can register
peer managers and assign workers through the authenticated APIs.

The local peer-list structures, manager registration, worker assignment, and
worker claim handshake are implemented. Tests cover empty lists, the
three-manager boundary and rejection of a fourth, duplicate peers, multiple
workers, snapshot protection, worker manager replacement, and concurrent
competing claims. Dispatch-planning tests cover percentage boundaries,
recipient snapshots, and manager queue separation. Future dispatch-route tests
cover percentage boundaries, recipient snapshots, queue separation, HTTP
forwarding, and a complete dry-run lifecycle with worker feedback. Follow-up
work may add persistence, delivery retries, and richer recovery tooling.
