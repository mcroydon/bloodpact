#!/usr/bin/env python3
"""Live 5-node Multi-Key Elle `list-append` Strict-Serializability Checker for bloodpact v0.3.2.

Runs concurrent multi-key `[r, append]` transactions across a live 5-node VSR+PAR cluster
while injecting SIGKILL leader failover + SIGSTOP/SIGCONT nemesis, then verifies the full
Adya/Elle dependency graph:
  - Incompatible prefix check (every observed list for key k is a prefix of the final list)
  - No duplicate appends & no lost committed appends
  - Write-Write (`ww`), Write-Read (`wr`), Anti-Dependency (`rw`), and Real-Time (`rt`) edges
  - Kahn topological cycle check proving strict serializability (zero G0/G1a/G1b/G1c/G-single/G2)!
"""

from collections import defaultdict, deque
import concurrent.futures
import json
import os
import random
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http_req(url, method="GET", body=None, headers=None, timeout=3.0):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw}


def wait_health(port, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            st, js = http_req(f"http://127.0.0.1:{port}/health", timeout=1.0)
            if st == 200 and js.get("ok"):
                return js
        except Exception:
            pass
        time.sleep(0.05)
    raise RuntimeError(f"node :{port} did not start")


def verify_elle_strict_serializable(history, final_lists):
    """Full Adya/Elle list-append cycle detector over (ww, wr, rw, rt) edges."""
    # history entries: {"id": int, "start": float, "end": float, "ops": [["r", k, [..]] | ["append", k, v]]}
    # 1. Map every appended value -> writing txn id, and check uniqueness.
    writer_of = {}
    for txn in history:
        for op in txn["ops"]:
            if op[0] == "append":
                k, v = op[1], op[2]
                assert (k, v) not in writer_of, f"duplicate append value {(k, v)}"
                writer_of[(k, v)] = txn["id"]

    # 2. Check prefix compatibility + no lost committed appends against final_lists.
    pos_in_final = {}
    for k, flist in final_lists.items():
        assert len(flist) == len(set(flist)), f"duplicate element in final list {k}: {flist}"
        for idx, v in enumerate(flist):
            pos_in_final[(k, v)] = idx

    for (k, v), tid in writer_of.items():
        assert (k, v) in pos_in_final, f"LOST COMMITTED APPEND: key={k} val={v} from txn={tid}"

    for txn in history:
        for op in txn["ops"]:
            if op[0] == "r":
                k, obs = op[1], op[2]
                flist = final_lists.get(k, [])
                assert flist[: len(obs)] == obs, f"INCOMPATIBLE PREFIX (G1/dirty/non-monotonic read) on {k}: obs={obs} vs final={flist}"

    # 3. Build Adya/Elle dependency graph: ww, wr, rw, rt
    adj = defaultdict(set)
    # 3a. ww edges from final list order per key
    for k, flist in final_lists.items():
        for i in range(len(flist) - 1):
            t1 = writer_of.get((k, flist[i]))
            t2 = writer_of.get((k, flist[i + 1]))
            if t1 is not None and t2 is not None and t1 != t2:
                adj[t1].add(t2)

    # 3b. wr and rw edges from every read observation
    for txn in history:
        tid = txn["id"]
        for op in txn["ops"]:
            if op[0] == "r":
                k, obs = op[1], op[2]
                flist = final_lists.get(k, [])
                if obs:
                    last_v = obs[-1]
                    w_tid = writer_of.get((k, last_v))
                    if w_tid is not None and w_tid != tid:
                        adj[w_tid].add(tid)  # wr: w_tid -> tid
                # rw anti-dependency: if another element follows obs in flist, tid -> next_writer
                if len(obs) < len(flist):
                    next_v = flist[len(obs)]
                    nw_tid = writer_of.get((k, next_v))
                    if nw_tid is not None and nw_tid != tid:
                        adj[tid].add(nw_tid)  # rw: tid -> nw_tid

    # 3c. rt real-time precedence edges (t1.end < t2.start => t1 -> t2)
    for t1 in history:
        for t2 in history:
            if t1["id"] != t2["id"] and t1["end"] < t2["start"]:
                adj[t1["id"]].add(t2["id"])

    # 4. Kahn topological sort to prove zero cycles across ww + wr + rw + rt!
    nodes = [t["id"] for t in history]
    indeg = {n: 0 for n in nodes}
    for u, vs in adj.items():
        for v in vs:
            if v in indeg:
                indeg[v] += 1
    q = deque([n for n, d in indeg.items() if d == 0])
    visited = 0
    while q:
        u = q.popleft()
        visited += 1
        for v in adj.get(u, ()):
            if v in indeg:
                indeg[v] -= 1
                if indeg[v] == 0:
                    q.append(v)
    assert visited == len(nodes), f"ELLE CYCLE DETECTED! visited={visited} != total={len(nodes)}"
    edge_count = sum(len(vs) for vs in adj.values())
    return edge_count


def main():
    bin_path = sys.argv[1] if len(sys.argv) > 1 else "./target/bloodpact"
    tmp = tempfile.mkdtemp(prefix="bloodpact_elle_")
    procs = []
    try:
        http_ports = [free_port() for _ in range(5)]
        peer_ports = [free_port() for _ in range(5)]
        peers_arg = ",".join(f"{i}=127.0.0.1:{peer_ports[i]}" for i in range(5))
        http_peers_arg = ",".join(f"{i}=127.0.0.1:{http_ports[i]}" for i in range(5))

        for i in range(5):
            ddir = os.path.join(tmp, f"n{i}")
            os.makedirs(ddir, exist_ok=True)
            logf = open(os.path.join(tmp, f"n{i}.log"), "wb")
            p = subprocess.Popen(
                [
                    bin_path, "node",
                    "--id", str(i),
                    "--http", f"127.0.0.1:{http_ports[i]}",
                    "--peer", f"127.0.0.1:{peer_ports[i]}",
                    "--peers", peers_arg,
                    "--http-peers", http_peers_arg,
                    "--shards", "1",
                    "--data", ddir,
                    "--no-sync",
                ],
                stdout=logf,
                stderr=logf,
            )
            procs.append((p, logf))

        for p in http_ports:
            wait_health(p)

        keys = ["k0", "k1", "k2", "k3"]
        val_lock = threading.Lock()
        next_val = [1]
        history = []
        hist_lock = threading.Lock()
        txn_id_ctr = [1]

        def run_worker(wid, count):
            rng = random.Random(1000 + wid)
            target = wid % 5
            rnum = 0
            for _ in range(count):
                rnum += 1
                ops = []
                # Each multi-key txn performs 2-4 mixed reads & unique appends across keys
                n_ops = rng.randint(2, 4)
                for _ in range(n_ops):
                    k = rng.choice(keys)
                    if rng.random() < 0.45:
                        ops.append(["r", k])
                    else:
                        with val_lock:
                            v = next_val[0]
                            next_val[0] += 1
                        ops.append(["append", k, v])
                if not any(o[0] == "r" for o in ops):
                    ops.append(["r", rng.choice(keys)])
                body = json.dumps({"ops": ops}).encode()
                t_start = time.perf_counter()
                for _attempt in range(25):
                    try:
                        st, js = http_req(
                            f"http://127.0.0.1:{http_ports[target]}/v1/txn",
                            method="POST",
                            body=body,
                            headers={
                                "Content-Type": "application/json",
                                "X-Client-Id": str(5000 + wid),
                                "X-Request-Num": str(rnum),
                            },
                            timeout=2.5,
                        )
                        if st == 200 and js.get("ok"):
                            t_end = time.perf_counter()
                            with hist_lock:
                                tid = txn_id_ctr[0]
                                txn_id_ctr[0] += 1
                                history.append({"id": tid, "start": t_start, "end": t_end, "ops": js["ops"]})
                            break
                        if st == 409 and "leader" in js:
                            target = int(js["leader"]) % 5
                        else:
                            target = (target + 1) % 5
                    except Exception:
                        target = (target + 1) % 5
                    time.sleep(0.05)

        # Nemesis thread: SIGKILL current primary mid-run + SIGSTOP/SIGCONT a backup!
        killed = []

        def nemesis():
            time.sleep(0.35)
            # Find current leader and SIGKILL it
            leader = 0
            for idx, p in enumerate(http_ports):
                try:
                    st, js = http_req(f"http://127.0.0.1:{p}/health", timeout=0.8)
                    if st == 200 and js.get("is_primary"):
                        leader = idx
                        break
                except Exception:
                    pass
            procs[leader][0].send_signal(signal.SIGKILL)
            procs[leader][0].wait(timeout=5)
            killed.append(leader)
            time.sleep(0.5)
            # SIGSTOP + SIGCONT another node briefly
            victim = (leader + 1) % 5
            procs[victim][0].send_signal(signal.SIGSTOP)
            time.sleep(0.25)
            procs[victim][0].send_signal(signal.SIGCONT)

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
            nf = ex.submit(nemesis)
            futs = [ex.submit(run_worker, w, 14) for w in range(4)]
            for f in futs:
                f.result()
            nf.result()

        # Final atomic read of all 4 keys via /v1/txn on surviving quorum
        alive = [i for i in range(5) if i not in killed]
        final_ops = [["r", k] for k in keys]
        final_lists = None
        target = alive[0]
        for _ in range(25):
            try:
                st, js = http_req(
                    f"http://127.0.0.1:{http_ports[target]}/v1/txn",
                    method="POST",
                    body=json.dumps({"ops": final_ops}).encode(),
                    headers={"Content-Type": "application/json", "X-Client-Id": "99999", "X-Request-Num": "1"},
                    timeout=3.0,
                )
                if st == 200 and js.get("ok"):
                    final_lists = {op[1]: op[2] for op in js["ops"]}
                    break
                if st == 409 and "leader" in js and int(js["leader"]) in alive:
                    target = int(js["leader"])
                else:
                    target = alive[(alive.index(target) + 1) % len(alive)]
            except Exception:
                target = alive[(alive.index(target) + 1) % len(alive)]
            time.sleep(0.1)
        assert final_lists is not None, "could not read final lists"

        edges = verify_elle_strict_serializable(history, final_lists)
        total_appends = sum(len(v) for v in final_lists.values())
        print(
            f"[PASS] elle:5node_multikey_strict_serializable -- txns={len(history)} "
            f"appends={total_appends} killed_leader={killed} adya_edges={edges} cycles=0"
        )
        print("ALL bloodpact v0.3.2 MULTI-KEY ELLE TRANSACTIONAL CHECKS PASSED (STRICTLY SERIALIZABLE)!")
    finally:
        for p, logf in procs:
            try:
                if p.poll() is None:
                    p.send_signal(signal.SIGCONT)
                    p.terminate()
                    p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
            try:
                logf.close()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
