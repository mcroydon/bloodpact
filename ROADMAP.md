# Bloodpact Roadmap

## v0.1.0 — SWIM+Lifeguard, VSR+PAR, Static Multi-VSR, DST & Jepsen ✅
- [x] Pure sans-I/O `pkg/wire` (BLAKE3-128 hash-chaining + CRC32 framing, fuzz-tested, `caps: []`)
- [x] Pure sans-I/O `pkg/swim` (SWIM + HashiCorp Lifeguard LHM + dogpile-resistant suspicion + HRW Rendezvous ring, `caps: []`)
- [x] Pure sans-I/O `pkg/vsr` (VSR + Protocol-Aware Recovery for disk bit-flips, leader read leases, client session deduplication, KV/CAS state machine, `caps: []`)
- [x] Pure sans-I/O `pkg/multivsr` (Cassandra/Ceph-PG-style static virtual-shard Multi-VSR with rotating primaries, `caps: []`)
- [x] `pkg/sim` TigerBeetle-style Deterministic Simulation Testing (DST) + Wing-Gong `cas-register` linearizability checker (`caps: []`)
- [x] `pkg/wal` checksummed WAL + `pkg/node` non-blocking `std.sys.Poll` TCP/HTTP daemon + `app/bloodpact` CLI
- [x] Live 5-node Jepsen chaos harness (`tools/jepsen_local.py`: SIGKILL, asymmetric partition + stale-leader read block, SIGSTOP/SIGCONT, live WAL bit-flip PAR repair, Multi-VSR) + official Clojure Jepsen/Knossos suite (`jepsen/`)

## v0.2.0 — Performance Sweep, Security Hardening, Snapshots, Config & TUI ✅ (Current)
- [x] **Performance sweep:** HTTP/1.1 Keep-Alive, cached shard WAL FDs, `O(log N)` binary-search `KvStore` — 2.0× faster replicated VSR writes (`3,898 ops/s`, `p50=0.10ms` keep-alive) and `18,067 ops/s` linearizable lease reads (`p50=0.05ms`)
- [x] **Security review & hardening:** Gated `/v1/admin/corrupt` behind `--enable-fault-injection` (`403` by default), added `--cluster-token` constant-time HTTP+peer auth, `MAX_VIEW_JUMP`, spoofed-sender checks, `431` header cap, peer RX cap, and Slowloris timeout sweep
- [x] Log compaction & periodic BLAKE3-verified snapshot installation (`InstallSnapshot` / `shard_N.snap`) verified in DST + live wiped-node rejoin probe
- [x] Live cluster TUI (`bloodpact --top`) showing per-shard views, primary leases, snapshot counters, SWIM LHM, and PAR repair counters
- [x] `.toml` / `.yml` / `.json` node & cluster config loader (`pkg/config`)

## v0.3.0 — Pure-Blood Peer mTLS 1.3 Mesh & OpenTelemetry Tracing ✅
- [x] **Mutual TLS 1.3 peer transport (`pkg/node/peer_mtls.blood`):** Pure-Blood `pkg/tls` + `MTLS1`/`AUTH1` CA-verified X.509 authentication across the SWIM/VSR mesh (`--peer-ca`/`--peer-cert`/`--peer-key`/`--peer-sni`)
- [x] **OpenTelemetry OTLP/HTTP tracing (`pkg/node/otel.blood`):** W3C `traceparent` + OTLP/HTTP JSON span export on `/v1/kv/*` & `/v1/cas/*`
- [x] **Live 3-node mTLS + rogue-CA rejection + OTEL CI probe (`tools/mtls_otel_probe.py`)**

## v0.3.1 — Online Whole-Shard Migration, Pluggable StateMachine & mTLS Hardening ✅ (Current)
- [x] **Pluggable `StateMachine` trait (`pkg/vsr/state.blood`):** Generic `StateMachine` trait (`apply_cmd`, `take_state_bytes`, `load_state_bytes`, `state_digest`) + `apply_replicated_log` implemented by `KvStore` so `b4`, `bloodkey`, and `bloodmist` can embed `pkg/vsr`/`pkg/multivsr` with custom commands
- [x] **Whole-shard online migration protocol (`pkg/vsr`, `pkg/multivsr`, `pkg/node`):** Explicit per-shard physical replica groups (`--replication-factor`), BLAKE3-verified `ShardReconfig` snapshot transfer + atomic replica group swap (`GET /v1/shards`, `POST /v1/shards/<sid>/migrate?from=<old>&to=<new>`), surviving dead-node replacement and subsequent primary failover
- [x] **Peer mTLS 1.3 symmetric-dial deadlock fix (`pkg/node/peer_mtls.blood`):** Non-blocking outbound mTLS 1.3 handshake with randomized 180–360 ms deadline jitter preventing simultaneous peer-startup deadlocks
- [x] **Live 4-node RF=3 shard migration & failover probe (`tools/migration_probe.py`)**

## v0.3.2 — Atomic Multi-Key Transactions & Elle Transactional Checker ✅ (Current)
- [x] **Atomic Multi-Key `list-append` Transactions (`POST /v1/txn`, `Command.Txn`):** Single-VSR-entry atomic multi-key read/append transactions (`pkg/vsr/state.blood`, `pkg/node/node.blood`) preserving strict serializability across leader failover
- [x] **Clojure Jepsen + Elle Checker (`jepsen/project.clj`, `jepsen/src/jepsen/bloodpact.clj`):** Added `elle "0.2.1"` & `--workload elle-append` (`:strict-serializable`) alongside `--workload cas-register`
- [x] **Live 5-Node Elle Cycle-Detector CI Suite (`tools/elle_txn_probe.py`):** Runs concurrent multi-key `[r, append]` transactions under live `SIGKILL` primary failover + `SIGSTOP`/`SIGCONT` nemesis and proves Adya/Elle `ww` + `wr` + `rw` + `rt` dependency-graph acyclicity (zero `G0`/`G1`/`G2`, zero lost updates, zero incompatible prefixes)
