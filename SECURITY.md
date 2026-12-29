# Security Policy

## Design Hardening
- **Zero `unsafe` & compile-time capability isolation:** `pkg/wire`, `pkg/swim`, `pkg/vsr`, `pkg/multivsr`, and `pkg/sim` declare `caps: []` (zero filesystem, network, process, or FFI access).
- **Zero-trap wire parsing:** All binary frames (`BPCT`), WAL records (`BPWL`), and HTTP headers use explicit bounds checks and return typed errors on truncation, bad magic, or CRC32/BLAKE3 mismatches.
- **Storage-fault resilience (PAR):** Corrupted on-disk WAL records are verified with CRC32 + BLAKE3-128 hash chains and repaired from healthy peers rather than panicking or silently truncating committed state.
- **Stale-leader read prevention:** Partitioned leaders automatically lose their read lease and refuse stale reads (`503 Service Unavailable`) until re-establishing quorum.

## Status
`bloodpact` is built on pre-alpha Blood `0.0.26`. Peer-to-peer transport currently runs unencrypted TCP (mutual TLS 1.3 via `pkg/tls` is scheduled for `v0.3.0`); deploy on a private VPC/overlay network until TLS transport lands.
