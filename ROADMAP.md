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

## v0.3.0 — Production Security, Rebalancing & Observability
- [ ] Pluggable `StateMachine` trait so `b4`, `bloodkey`, and `bloodmist` can embed `pkg/vsr`/`pkg/multivsr` with custom commands
- [ ] Mutual TLS 1.3 peer transport (`pkg/tls`)
- [ ] Whole-shard migration protocol (snapshot transfer + atomic 3-node group replica swap when scaling physical nodes up/down)
- [ ] OpenTelemetry OTLP tracing (`pkg/otel`) across view changes, quorum commits, and PAR repairs
- [ ] Multi-key `elle` transactional checker in Clojure Jepsen CI workflow
