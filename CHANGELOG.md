# Changelog

All notable changes to `bloodpact` are documented in this file.

## [0.3.0] — 2026-12-29

### Added
- **Pure-Blood Peer mTLS 1.3 (`pkg/node/peer_mtls.blood`):** Full TLS 1.3 (`pkg/tls`) + in-tunnel `MTLS1`/`AUTH1` CA-verified X.509 client-certificate challenge-response authentication across the SWIM/VSR peer mesh (`--peer-ca`, `--peer-cert`, `--peer-key`, `--peer-sni`), with zero FFI and `0 unsafe`. Untrusted or rogue peer certificates are rejected before any VSR/SWIM frames are processed.
- **End-to-End OpenTelemetry Tracing (`pkg/node/otel.blood`):** Pure-Blood `pkg/otel` W3C `traceparent` extraction and OTLP/HTTP JSON span export (`OTEL_EXPORTER_OTLP_ENDPOINT` / `OTEL_SERVICE_NAME`) on `/v1/kv/*` and `/v1/cas/*` consensus operations.
- **Live 3-Node Peer mTLS + OTEL Probe (`tools/mtls_otel_probe.py`):** Wired into `.github/workflows/ci.yml`, verifying 3-node mTLS leader election, VSR quorum PUT/GET/CAS, untrusted rogue peer rejection, and OTLP/HTTP JSON trace delivery (`5/5` probes passing, `23/23` unit/DST tests, `0` lint findings).

## [0.2.0] — 2026-12-28

### Added
- **Log Compaction & BLAKE3-Verified Snapshots (`InstallSnapshot` / `InstallSnapshotOk`):**
  - `vsr.Snapshot` + `Replica.take_snapshot()` / `Replica.install_snapshot()` + `Replica.from_snapshot_and_wal()` with `snapshot_op`-relative log indexing.
  - Durable atomic `shard_N.snap` (`BPSN` magic + BLAKE3-128 checksum) persistence + WAL truncation in `pkg/wal`, automatic periodic compaction (`--snapshot-threshold`, default `512`), on-demand `POST /v1/admin/snapshot`, and automatic `InstallSnapshot` transfer for lagging or freshly wiped rejoining replicas.
- **Multi-Format Config Loader (`pkg/config`):** Auto-dispatches `.toml` (default), `.yml`/`.yaml`, and `.json` cluster configs by filename extension.
- **Live Cluster TUI (`bloodpact --top --target 127.0.0.1:8101`):** Real-time dashboard built on Blood `tui` + `ui.tokens.PackedColor` displaying VSR role/view/op/commit, lease reads, PAR repairs, snapshot compaction counters, SWIM Lifeguard LHM, alive peers, and BLAKE3 state digest.

### Performance
- **HTTP/1.1 Keep-Alive + Pipelining (`pkg/node`):** Persistent client connections across KV/CAS/admin endpoints.
- **Cached Shard WAL Append FDs (`pkg/wal`, `pkg/node`):** Eliminates per-write `open`/`close` syscalls.
- **O(log N) Binary-Search `KvStore` (`pkg/vsr`):** Replaces linear key scan in `KvStore.get`/`KvStore.put`.
- **Measured 3-Node Local Cluster Speedup (`v0.1.0` -> `v0.2.0`):**
  - 3-node VSR replicated PUTs (one-shot): `1,949 ops/s` (`p50=0.50ms`, `p99=0.91ms`) -> **`3,898 ops/s` (`p50=0.22ms`, `p99=0.58ms`)** (**2.0× faster**).
  - 3-node VSR replicated PUTs (Keep-Alive): **`p50=0.10ms`, `p99=0.20ms`** (**5× lower median latency**).
  - 3-node Linearizable Lease GETs (Keep-Alive): `10,503 ops/s` (`p50=0.09ms`) -> **`18,067 ops/s` (`p50=0.05ms`, `p99=0.08ms`)**.

### Security
- **Fault-Injection Gating:** `/v1/admin/corrupt` now returns `403 Forbidden` by default unless explicitly opted in via `--enable-fault-injection`.
- **Optional Cluster Auth Token (`--cluster-token`):** Enforces constant-time `wire.ct_eq_str` validation on both HTTP (`X-Cluster-Token`) and peer wire frames.
- **DoS & Wire Hardening:** Enforces `MAX_VIEW_JUMP = 10_000`, `from < replica_count` sender validation, `MAX_DECODE_ENTRIES = 65_536`, `MAX_KEY_LEN = 4_096`, `MAX_VALUE_LEN = 1 MiB`, `MAX_HTTP_HEADER_BYTES = 16 KiB` (`431`), `MAX_PEER_RX_BYTES = 16 MiB + 64 KiB`, and Slowloris header timeout (`10s`) / idle connection sweep (`30s`).
- **Verification:** `0` lint findings, `23/23` Blood unit/DST/security/TUI tests, `8/8` live multi-node Jepsen, Security, Snapshot & PAR probes passing.

## [0.1.0] — 2026-12-28

Initial public release built and verified on **Blood `0.0.26`** (MIT License, `0 unsafe`, `0` lint findings).

### Added
- **`pkg/wire` (`caps: []`):** Zero-trap binary framing (`BPCT`), CRC32 frame integrity checks, and BLAKE3-128 hash-chaining.
- **`pkg/swim` (`caps: []`):** Pure sans-I/O SWIM + HashiCorp Lifeguard membership protocol (Local Health Multiplier, dogpile-resistant suspicion timers, indirect `PingReq` probing, incarnation self-refutation, and HRW Rendezvous placement ring).
- **`pkg/vsr` (`caps: []`):** Pure sans-I/O Viewstamped Replication Revisited + Protocol-Aware Recovery (VSR + PAR) with BLAKE3-128 hash-chained log entries, automatic peer repair of storage-corrupted sectors, leader read leases with quorum fallback, client session deduplication, and deterministic KV/CAS state machine.
- **`pkg/multivsr` (`caps: []`):** Static virtual-shard Multi-VSR multiplexer (`blake3(key) % num_shards`) with rotating primaries across physical nodes and sorted multi-shard prefix listing.
- **`pkg/sim` (`caps: []`):** TigerBeetle-style Deterministic Simulation Testing harness (packet drop/duplication/reordering, asymmetric partitions, node crashes/restarts, disk bit-flips, and built-in Wing-Gong `cas-register` linearizability checker).
- **`pkg/wal`, `pkg/node`, `app/bloodpact`:** Crash-safe checksummed WAL (`BPWL`), non-blocking `std.sys.Poll` framed TCP peer mesh + HTTP/1.1 JSON client server, and `bloodpact` CLI binary.
- **Jepsen Verification (`tools/jepsen_local.py`, `jepsen/`):** Live 5-node chaos + linearizability harness (SIGKILL, asymmetric leader partition + stale read rejection, SIGSTOP/SIGCONT, live WAL bit-flip PAR self-heal, Multi-VSR, EDN history export) and official Clojure Jepsen (`0.3.8`) + Knossos (`0.3.12`) test suite.
