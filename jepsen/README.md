# `bloodpact` Official Jepsen Suite

This directory contains a genuine Clojure **Jepsen (`0.3.8`) + Knossos (`0.3.12`)** test suite for **`bloodpact`**.

## What It Tests
- **Model:** `knossos.model/cas-register` (strict linearizability across concurrent `:read`, `:write`, and `:cas` operations on `/v1/kv/x` and `/v1/cas/x`).
- **Nemeses (`--nemesis-kind`):**
  - `partition`: Random halves iptables network partitions (verifying view change + leader lease expiration + stale-leader rejection).
  - `pause`: `SIGSTOP` / `SIGCONT` process stalls (`nemesis/hammer-time`).
  - `bitflip`: Stops a live node, flips a byte inside `/var/lib/bloodpact/shard_0.wal` on disk, and restarts it to prove **Protocol-Aware Recovery (PAR)** heals the corrupted sector from healthy peers with zero data loss.

## Running

### 1. Zero-Dependency Local 5-Node Jepsen Harness (macOS & Linux)
Runs 5 live `target/bloodpact` processes behind a TCP nemesis proxy mesh, checks exact Wing-Gong/Knossos linearizability, and exports a Clojure EDN history to `jepsen/histories/latest.edn`:
```sh
python3 tools/jepsen_local.py
```

### 2. Official Clojure Jepsen (against 5 Linux containers or VMs)
```sh
# Build the Linux bloodpact binary, then run inside the Jepsen control image:
docker build -t bloodpact-jepsen jepsen/
docker run --rm -v "$(pwd)/target/bloodpact:/opt/bloodpact/bloodpact:ro" \
  bloodpact-jepsen --nodes n1,n2,n3,n4,n5 --nemesis-kind partition --time-limit 60
```

### 3. Verify Exported EDN Histories Directly with Knossos
You can also feed `jepsen/histories/latest.edn` directly to `knossos.competition/analysis` inside `lein repl`!
