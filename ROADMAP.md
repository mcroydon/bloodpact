# Bloodpact Roadmap

## v0.1.0 — SWIM+Lifeguard, VSR+PAR, Static Multi-VSR, DST & Jepsen ✅ (Current)
- [x] Pure sans-I/O `pkg/wire` (BLAKE3-128 hash-chaining + CRC32 framing, fuzz-tested, `caps: []`)
- [x] Pure sans-I/O `pkg/swim` (SWIM + HashiCorp Lifeguard LHM + dogpile-resistant suspicion + HRW Rendezvous ring, `caps: []`)
- [x] Pure sans-I/O `pkg/vsr` (VSR + Protocol-Aware Recovery for disk bit-flips, leader read leases, client session deduplication, KV/CAS state machine, `caps: []`)
- [x] Pure sans-I/O `pkg/multivsr` (Cassandra/Ceph-PG-style static virtual-shard Multi-VSR with rotating primaries, `caps: []`)
- [x] `pkg/sim` TigerBeetle-style Deterministic Simulation Testing (DST) + Wing-Gong `cas-register` linearizability checker (`caps: []`)
- [x] `pkg/wal` checksummed WAL + `pkg/node` non-blocking `std.sys.Poll` TCP/HTTP daemon + `app/bloodpact` CLI
- [x] Live 5-node Jepsen chaos harness (`tools/jepsen_local.py`: SIGKILL, asymmetric partition + stale-leader read block, SIGSTOP/SIGCONT, live WAL bit-flip PAR repair, Multi-VSR) + official Clojure Jepsen/Knossos suite (`jepsen/`)

## v0.2.0 — Snapshotting, Compaction, TUI & Embeddable State-Machine API
- [ ] **Performance sweep:** Benchmark VSR commit throughput/p99 latency, optimize batching/pipelining (`Prepare` batches, zero-copy framing), and profile Multi-VSR shard scaling
- [ ] **Security review:** Full adversarial audit of wire framing, HTTP/peer parsers, DoS bounds (`MAX_LOG_ENTRIES`, connection/frame limits, slow-peer isolation), and VSR view-change spoofing resistance
- [ ] Log compaction & periodic BLAKE3-verified snapshot installation (`InstallSnapshot` for lagging/rejoining replicas)
- [ ] Pluggable `StateMachine` trait so `b4` (S3/R2 metadata), `bloodkey`, and `bloodmist` can embed `pkg/vsr`/`pkg/multivsr` with custom commands
- [ ] Live cluster TUI (`bloodpact --top`) showing per-shard views, primary leases, SWIM LHM, and PAR repair counters
- [ ] `.toml` / `.yml` / `.json` node & cluster config loader

## v0.3.0 — Production Security, Rebalancing & Observability
- [ ] Mutual TLS 1.3 peer transport (`pkg/tls`) and authenticated client API tokens
- [ ] Whole-shard migration protocol (snapshot transfer + atomic 3-node group replica swap when scaling physical nodes up/down)
- [ ] OpenTelemetry OTLP tracing (`pkg/otel`) across view changes, quorum commits, and PAR repairs
- [ ] Multi-key `elle` transactional checker in Clojure Jepsen CI workflow
