# bloodpact

**Unbreakable distributed consensus & cluster membership in 100% pure Blood (`0.0.28`)** — zero `unsafe`, `0` lint findings, statically-linked **AWS-LC TLS 1.3 & Ed25519 Peer mTLS**, **HTTP/2 (`h2c`)**, **OpenTelemetry**, MIT licensed.

Built to give **`b4`** (S3/R2 object store), **`bloodrow`** (serverless SQLite 3 / D1), **`bloodkey`**, and **`bloodmist`** a small, auditable, storage-fault-tolerant distributed core that scales down to a single embedded node and scales up across multi-node clusters.

```text
┌────────────────────────────────────────────────────────────────────────────┐
│  bloodpact (Blood 0.0.28 · AWS-LC Ed25519 Peer mTLS · 0 unsafe · 0 lints)  │
├─────────────────────────────────────┬──────────────────────────────────────┤
│  Layer 1: SWIM + Lifeguard          │  Layer 2: VSR + PAR + Multi-VSR      │
│  (pkg/swim, caps: [])               │  (pkg/vsr, pkg/multivsr, caps: [])   │
│  • Peer-to-peer Ping/PingReq/Ack    │  • Deterministic view rotation       │
│  • Lifeguard Local Health (LHM)     │    primary = (shard_id + view) % N   │
│  • Dogpile-resistant suspicion      │  • BLAKE3-128 hash-chained log       │
│  • Incarnation self-refutation      │  • Protocol-Aware Recovery (PAR):    │
│  • HRW Rendezvous node placement    │    corrupt WAL sectors auto-heal     │
│    (drives B4 4+2 RS shards)        │    from healthy peers                │
│                                     │  • Leader read leases (0-RTT reads)  │
│                                     │  • Multi-key atomic txns (/v1/txn)   │
│                                     │  • Static virtual shards + migration │
├─────────────────────────────────────┴──────────────────────────────────────┤
│  Verification Pyramid                                                      │
│  1. pkg/sim (caps: []): TigerBeetle-style DST + Wing-Gong linearizability  │
│  2. tools/jepsen_local.py: Live 5-node SIGKILL / partition / SIGSTOP /     │
│     real WAL bit-flip chaos harness + Jepsen EDN history export            │
│  3. jepsen/: Official Clojure Jepsen 0.3.8 + Knossos (cas-register) &      │
│     Elle (list-append) live Adya cycle-detector CI suite                   │
└────────────────────────────────────────────────────────────────────────────┘
```

## Architecture & Packages

| Package | Capabilities | Purpose |
|---|---|---|
| `pkg/wire` | `caps: []` | Zero-trap binary framing (`BPCT`), CRC32 frame checks, BLAKE3-128 hash-chaining |
| `pkg/swim` | `caps: []` | Sans-I/O **SWIM + HashiCorp Lifeguard** membership + Highest Random Weight (HRW) placement ring |
| `pkg/vsr` | `caps: []` | Sans-I/O **Viewstamped Replication Revisited + Protocol-Aware Recovery (VSR + PAR)**, leader read leases, client idempotency sessions, pluggable `StateMachine` trait, deterministic KV/CAS & multi-key atomic transaction state machine |
| `pkg/multivsr` | `caps: []` | Cassandra/Ceph-PG-style **static virtual-shard Multi-VSR** (`blake3(key) % S`) with online whole-shard migration spreading primaries evenly across physical nodes |
| `pkg/sim` | `caps: []` | **Deterministic Simulation Testing (DST)** engine (lossy/reordering network, asymmetric partitions, crash/restart, disk bit-flips, Wing-Gong `cas-register` linearizability oracle) |
| `pkg/wal` | `caps: [.Fs]` | Checksummed, crash-safe on-disk WAL (`BPWL`) + automatic log compaction & BLAKE3-verified snapshots (`BPSN`), cached append FDs, and explicit `corrupt_ops` PAR surfacing |
| `pkg/config` | `caps: [.Fs]` | Multi-format `.toml` / `.yml` / `.json` node & cluster configuration loader |
| `pkg/node` | `[.Clock, .Fs, .Net, .Random, .Stdio]` | Non-blocking `std.sys.Poll` TCP peer mesh with **AWS-LC TLS 1.3 & Ed25519 Peer mTLS** (`tls.awslc`/`crypto.awslc`), HTTP/1.1 & **HTTP/2 (`h2c`)** JSON client API (`/v1/kv`, `/v1/cas`, atomic `/v1/txn`), OpenTelemetry (`pkg/otel`), `--cluster-token`, Slowloris/header caps, and fault-injection gating |
| `app/bloodpact` | CLI + Daemon + TUI | Standalone `bloodpact node` binary & live cluster dashboard (`bloodpact --top`) |

## Quickstart

```sh
# 1. Check, lint (0 findings), and run all unit + TigerBeetle-style DST tests
blood check
blood lint
blood test

# 2. Build optimized native binary
blood build bloodpact.main --opt 3 --lto thin -o target/bloodpact

# 3. Run the live 5-node Jepsen chaos + linearizability + on-disk WAL bit-flip suite
python3 tools/jepsen_local.py
```

### Single-Node Mode, Config Files & Live TUI
```sh
./target/bloodpact node --id 0 --http 127.0.0.1:8100 --peer 127.0.0.1:7100 --data ./data/n0 --shards 4
./target/bloodpact node --config cluster.toml   # also supports .yml/.yaml and .json
./target/bloodpact --top --target 127.0.0.1:8100
curl -X PUT -d 'hello' http://127.0.0.1:8100/v1/kv/greeting
curl http://127.0.0.1:8100/v1/kv/greeting
curl -X POST -d 'world' 'http://127.0.0.1:8100/v1/cas/greeting?expected=hello'
curl -X POST -H 'Content-Type: application/json' -d '{"ops":[["append","list:a",1],["r","list:a"]]}' http://127.0.0.1:8100/v1/txn
curl http://127.0.0.1:8100/health
```

### Measured 3-Node Local Performance (`v0.2.0`)
- **3-node replicated VSR PUTs (Keep-Alive):** `p50 = 0.10ms`, `p99 = 0.20ms` (one-shot TCP: `3,898 ops/s`, 2.0× faster than `v0.1.0`)
- **3-node linearizable lease GETs (Keep-Alive):** **`18,067 ops/s`**, `p50 = 0.05ms`, `p99 = 0.08ms`

### Official Clojure Jepsen Suite (Knossos + Elle)
See [jepsen/README.md](jepsen/README.md) for running the genuine Clojure Jepsen (`0.3.8`) + Knossos (`cas-register`) & Elle (`list-append` multi-key transactional Adya cycle detector) test harness (`partition`, `pause`, and `bitflip` nemeses).

## Roadmap
See [ROADMAP.md](ROADMAP.md) — covering shipped **`v0.3.5`** (log compaction/snapshots, live TUI `bloodpact --top`, `.toml`/`.yml`/`.json` configs, statically-linked AWS-LC TLS 1.3 & Ed25519 Peer mTLS, `h2c` client API, OpenTelemetry tracing, online whole-shard migration, multi-key atomic `/v1/txn` with Elle verification, and production integration powering **`b4`**, **`bloodrow`**, and **`bloodmist`**).

## License
MIT — Copyright (c) 2026 Matt Croydon.
