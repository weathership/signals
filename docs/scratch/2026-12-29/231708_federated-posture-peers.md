# Federated peers may request workload postures

`DeclareActivity` now admits every `peers[].id` in
`config/platform/peer-contract.json`, unioned with the standing queue-share
set so opslab (Iroh, not a contract row) still declares.

Queue-share ingest and the workload catalog stay on
`signals.engine.queue_share.ALLOWED_PEERS`. A posture is a request. A GPU
floor written into `queues.yaml` is not.

A missing or unreadable contract falls back to that standing set. An unknown
name is still `#CO.00000001.UNKNOWNPEER`.

The protocol sentence is in `components/signals-protocol`
`specification/protocol/coordination_activities.md`.
