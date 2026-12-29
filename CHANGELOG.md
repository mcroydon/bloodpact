# Changelog

All notable changes to `bloodpact` are documented in this file.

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
