# bloodpact

**Unbreakable distributed consensus & cluster membership in 100% pure Blood (`0.0.26`)** — zero `unsafe`, zero external runtime dependencies, MIT licensed.

Built to give **`b4`** (S3/R2 object store), **`bloodkey`**, and **`bloodmist`** a small, auditable, storage-fault-tolerant distributed core that scales down to a single embedded node and scales up across multi-node clusters.

```text
┌────────────────────────────────────────────────────────────────────────────┐
│  bloodpact (Pure Blood 0.0.26 · 0 unsafe · 0 lint findings)                │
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
│                                     │  • Static virtual shards (S groups)  │
├─────────────────────────────────────┴──────────────────────────────────────┤
│  Verification Pyramid                                                      │
│  1. pkg/sim (caps: []): TigerBeetle-style DST + Wing-Gong linearizability  │
│  2. tools/jepsen_local.py: Live 5-node SIGKILL / partition / SIGSTOP /     │
│     real WAL bit-flip chaos harness + Jepsen EDN history export            │
│  3. jepsen/: Official Clojure Jepsen 0.3.8 + Knossos cas-register suite    │
└────────────────────────────────────────────────────────────────────────────┘
```

## Architecture & Packages

| Package | Capabilities | Purpose |
|---|---|---|
| `pkg/wire` | `caps: []` | Zero-trap binary framing (`BPCT`), CRC32 frame checks, BLAKE3-128 hash-chaining |
| `pkg/swim` | `caps: []` | Sans-I/O **SWIM + HashiCorp Lifeguard** membership + Highest Random Weight (HRW) placement ring |
| `pkg/vsr` | `caps: []` | Sans-I/O **Viewstamped Replication Revisited + Protocol-Aware Recovery (VSR + PAR)**, leader read leases, client idempotency sessions, deterministic KV/CAS state machine |
| `pkg/multivsr` | `caps: []` | Cassandra/Ceph-PG-style **static virtual-shard Multi-VSR** (`blake3(key) % S`) spreading primaries evenly across physical nodes |
| `pkg/sim` | `caps: []` | **Deterministic Simulation Testing (DST)** engine (lossy/reordering network, asymmetric partitions, crash/restart, disk bit-flips, Wing-Gong `cas-register` linearizability oracle) |
| `pkg/wal` | `caps: [.Fs]` | Checksummed, crash-safe on-disk WAL (`BPWL`) + BLAKE3-verified snapshots (`BPSN`), cached append FDs, and explicit `corrupt_ops` PAR surfacing |
| `pkg/config` | `caps: [.Fs]` | Multi-format `.toml` / `.yml` / `.json` node & cluster configuration loader |
| `pkg/node` | `[.Clock, .Fs, .Net, .Random, .Stdio]` | Non-blocking `std.sys.Poll` TCP peer mesh + HTTP/1.1 Keep-Alive JSON server (`--cluster-token`, Slowloris/header caps, fault-injection gating) |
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
curl http://127.0.0.1:8100/health
```

### Measured 3-Node Local Performance (`v0.2.0`)
- **3-node replicated VSR PUTs (Keep-Alive):** `p50 = 0.10ms`, `p99 = 0.20ms` (one-shot TCP: `3,898 ops/s`, 2.0× faster than `v0.1.0`)
- **3-node linearizable lease GETs (Keep-Alive):** **`18,067 ops/s`**, `p50 = 0.05ms`, `p99 = 0.08ms`

### Official Clojure Jepsen Suite
See [jepsen/README.md](jepsen/README.md) for running the genuine Clojure Jepsen (`0.3.8`) + Knossos (`0.3.12`) test harness (`partition`, `pause`, and `bitflip` nemeses).

## Roadmap
See [ROADMAP.md](ROADMAP.md) — next up: log compaction/snapshotting, live TUI (`bloodpact --top`), `.toml`/`.yml`/`.json` cluster configs, TLS 1.3 peer transport, OpenTelemetry tracing, and direct embedding into **`b4`** (pure-Blood R2/S3 object store).

## License
MIT — Copyright (c) 2026 Matt Croydon.
