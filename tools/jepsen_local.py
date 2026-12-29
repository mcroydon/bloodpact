#!/usr/bin/env python3
"""Live 5-node Jepsen-style Chaos & Knossos/Wing-Gong Linearizability Suite for `bloodpact`.

Spawns 5 real `target/bloodpact` OS processes on localhost behind an in-process TCP
nemesis proxy mesh, exercises real faults (leader SIGKILL + WAL restart, asymmetric
network partitions + stale-leader read checks, SIGSTOP/SIGCONT GC pauses, and real
on-disk WAL sector bit-flip corruption -> PAR repair), verifies strict linearizability
against the `cas-register` model, and exports a standard Jepsen `.edn` history file.
"""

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
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "target", "bloodpact")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class NemesisProxyMesh:
    """TCP proxy mesh sitting between all cluster nodes so we can inject real asymmetric
    partitions and drop connections cleanly on macOS & Linux without root/iptables."""

    def __init__(self, n: int, real_peer_ports: list[int]):
        self.n = n
        self.real_ports = real_peer_ports
        # proxy_ports[src][dst] is the TCP port that `src` connects to in order to reach `dst`.
        self.proxy_ports: list[list[int]] = [[0] * n for _ in range(n)]
        self.blocked: set[tuple[int, int]] = set()
        self.active_sockets: dict[tuple[int, int], list[socket.socket]] = {}
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.listeners: list[socket.socket] = []

        for src in range(n):
            for dst in range(n):
                if src == dst:
                    self.proxy_ports[src][dst] = real_peer_ports[dst]
                    continue
                ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                ls.bind(("127.0.0.1", 0))
                ls.listen(32)
                ls.settimeout(0.1)
                self.proxy_ports[src][dst] = ls.getsockname()[1]
                self.listeners.append(ls)
                t = threading.Thread(target=self._accept_loop, args=(ls, src, dst), daemon=True)
                t.start()

    def _accept_loop(self, ls: socket.socket, src: int, dst: int):
        while not self.stop_event.is_set():
            try:
                client, _ = ls.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                if (src, dst) in self.blocked:
                    client.close()
                    continue
            try:
                upstream = socket.create_connection(("127.0.0.1", self.real_ports[dst]), timeout=0.5)
            except OSError:
                client.close()
                continue
            with self.lock:
                if (src, dst) in self.blocked:
                    client.close()
                    upstream.close()
                    continue
                self.active_sockets.setdefault((src, dst), []).extend([client, upstream])
            threading.Thread(target=self._pipe, args=(client, upstream, src, dst), daemon=True).start()
            threading.Thread(target=self._pipe, args=(upstream, client, src, dst), daemon=True).start()

    def _pipe(self, a: socket.socket, b: socket.socket, src: int, dst: int):
        try:
            while not self.stop_event.is_set():
                data = a.recv(8192)
                if not data:
                    break
                with self.lock:
                    if (src, dst) in self.blocked:
                        break
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    s.close()
                except OSError:
                    pass

    def isolate(self, victim: int):
        with self.lock:
            for other in range(self.n):
                if other != victim:
                    self.blocked.add((victim, other))
                    self.blocked.add((other, victim))
                    for pair in ((victim, other), (other, victim)):
                        for s in self.active_sockets.pop(pair, []):
                            try:
                                s.shutdown(socket.SHUT_RDWR)
                            except OSError:
                                pass
                            try:
                                s.close()
                            except OSError:
                                pass

    def heal_all(self):
        with self.lock:
            self.blocked.clear()

    def close(self):
        self.stop_event.set()
        for ls in self.listeners:
            try:
                ls.close()
            except OSError:
                pass
        with self.lock:
            for socks in self.active_sockets.values():
                for s in socks:
                    try:
                        s.close()
                    except OSError:
                        pass
            self.active_sockets.clear()


class LiveCluster:
    def __init__(self, n: int = 5, shards: int = 1):
        self.n = n
        self.shards = shards
        self.tmp = tempfile.mkdtemp(prefix="bloodpact_jepsen_")
        self.http_ports = [free_port() for _ in range(n)]
        self.peer_ports = [free_port() for _ in range(n)]
        self.mesh = NemesisProxyMesh(n, self.peer_ports)
        self.procs: list[subprocess.Popen | None] = [None] * n
        self.data_dirs = [os.path.join(self.tmp, f"n{i}") for i in range(n)]
        for i in range(n):
            self.start_node(i)

    def start_node(self, i: int):
        peers_arg = ",".join(f"{j}=127.0.0.1:{self.mesh.proxy_ports[i][j]}" for j in range(self.n))
        http_peers_arg = ",".join(f"{j}=127.0.0.1:{self.http_ports[j]}" for j in range(self.n))
        cmd = [
            BIN, "node",
            "--id", str(i),
            "--http", f"127.0.0.1:{self.http_ports[i]}",
            "--peer", f"127.0.0.1:{self.peer_ports[i]}",
            "--peers", peers_arg,
            "--http-peers", http_peers_arg,
            "--data", self.data_dirs[i],
            "--shards", str(self.shards),
            "--no-sync",
        ]
        log_f = open(os.path.join(self.tmp, f"n{i}.log"), "ab")
        self.procs[i] = subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT)

    def kill_node(self, i: int):
        p = self.procs[i]
        if p is not None and p.poll() is None:
            p.kill()
            p.wait(timeout=3)
        self.procs[i] = None

    def pause_node(self, i: int):
        p = self.procs[i]
        if p is not None and p.poll() is None:
            os.kill(p.pid, signal.SIGSTOP)

    def resume_node(self, i: int):
        p = self.procs[i]
        if p is not None and p.poll() is None:
            os.kill(p.pid, signal.SIGCONT)

    def http_req(self, i: int, method: str, path: str, body: bytes | None = None,
                 headers: dict[str, str] | None = None, timeout: float = 3.5) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.http_ports[i]}{path}"
        req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}
        except Exception as e:
            return 0, {"error": str(e)}

    def health(self, i: int) -> dict | None:
        code, data = self.http_req(i, "GET", "/health", timeout=1.0)
        return data if code == 200 else None

    def wait_ready(self, timeout: float = 8.0) -> int:
        deadline = time.time() + timeout
        while time.time() < deadline:
            primary = None
            up = 0
            for i in range(self.n):
                h = self.health(i)
                if h and h.get("ok"):
                    up += 1
                    if h.get("is_primary"):
                        primary = i
            if up == self.n and primary is not None:
                return primary
            time.sleep(0.08)
        raise RuntimeError("cluster did not become ready in time")

    def find_primary(self, exclude: set[int] | None = None) -> int | None:
        exclude = exclude or set()
        best = None
        best_view = -1
        for i in range(self.n):
            if i in exclude:
                continue
            h = self.health(i)
            if h and h.get("is_primary") and h.get("status") == "normal":
                if h["view"] >= best_view:
                    best_view = h["view"]
                    best = i
        return best

    def close(self):
        for i in range(self.n):
            p = self.procs[i]
            if p is not None and p.poll() is None:
                try:
                    os.kill(p.pid, signal.SIGCONT)
                except OSError:
                    pass
                p.kill()
                p.wait(timeout=3)
        self.mesh.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Wing-Gong / Knossos Exact `cas-register` Linearizability Checker + EDN Export
# ---------------------------------------------------------------------------

def check_cas_linearizable(ops: list[dict], initial=None) -> bool:
    """Exact Wing-Gong DFS linearizability verifier for `cas-register`.
    Each op has: invoke, finish (None if indeterminate/:info), kind ('read'|'write'|'cas'),
    expected, arg, ok, ret_val.
    """
    n = len(ops)
    if n == 0:
        return True
    used = [False] * n
    memo: set[tuple[int, object]] = set()

    def step(state, op):
        k = op["kind"]
        indet = op["finish"] is None
        if k == "read":
            if indet or state == op["ret_val"]:
                return True, state
            return False, state
        if k == "write":
            return True, op["arg"]
        if k == "cas":
            matches = (state == op["expected"])
            if indet:
                return True, (op["arg"] if matches else state)
            if op["ok"]:
                return (True, op["arg"]) if matches else (False, state)
            return (True, state) if not matches else (False, state)
        return False, state

    def dfs(mask: int, state) -> bool:
        key = (mask, state)
        if key in memo:
            return False
        min_fin = float("inf")
        any_completed = False
        for i in range(n):
            if not used[i] and ops[i]["finish"] is not None:
                any_completed = True
                if ops[i]["finish"] < min_fin:
                    min_fin = ops[i]["finish"]
        if not any_completed:
            return True
        for i in range(n):
            if used[i]:
                continue
            if ops[i]["invoke"] > min_fin:
                continue
            ok, nxt = step(state, ops[i])
            if ok:
                used[i] = True
                if dfs(mask | (1 << i), nxt):
                    return True
                used[i] = False
        memo.add(key)
        return False

    return dfs(0, initial)


def export_jepsen_edn(ops: list[dict], out_path: str):
    """Exports a standard Jepsen/Knossos EDN history vector for inspection by Clojure Knossos."""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    events = []
    for idx, op in enumerate(ops):
        proc = op.get("process", idx % 5)
        f_kw = f":{op['kind']}"
        if op["kind"] == "read":
            inv_val = "nil"
            ok_val = "nil" if op["ret_val"] is None else str(op["ret_val"])
        elif op["kind"] == "write":
            inv_val = str(op["arg"])
            ok_val = str(op["arg"])
        else:
            exp_s = "nil" if op["expected"] is None else str(op["expected"])
            inv_val = f"[{exp_s} {op['arg']}]"
            ok_val = inv_val
        events.append((op["invoke"], f"{{:type :invoke, :f {f_kw}, :value {inv_val}, :process {proc}, :time {int(op['invoke'] * 1e9)}}}"))
        if op["finish"] is None:
            events.append((op["invoke"] + 0.001, f"{{:type :info, :f {f_kw}, :value {inv_val}, :process {proc}, :error :timeout, :time {int((op['invoke'] + 0.001) * 1e9)}}}"))
        elif op["ok"]:
            events.append((op["finish"], f"{{:type :ok, :f {f_kw}, :value {ok_val}, :process {proc}, :time {int(op['finish'] * 1e9)}}}"))
        else:
            events.append((op["finish"], f"{{:type :fail, :f {f_kw}, :value {inv_val}, :process {proc}, :time {int(op['finish'] * 1e9)}}}"))
    events.sort(key=lambda x: x[0])
    with open(out_path, "w") as f:
        f.write("[\n")
        for _, line in events:
            f.write(f"  {line}\n")
        f.write("]\n")


# ---------------------------------------------------------------------------
# Live 5-Node Jepsen Test Scenarios
# ---------------------------------------------------------------------------

def run_cas_client_op(cluster: LiveCluster, key: str, kind: str, arg=None, expected=None,
                      client_id: int = 1, req_num: int = 1, target: int | None = None) -> dict:
    t0 = time.monotonic()
    node = target if target is not None else cluster.find_primary()
    if node is None:
        node = random.randrange(cluster.n)

    hdrs = {"X-Client-Id": str(client_id), "X-Request-Num": str(req_num)}
    for _attempt in range(3):
        if kind == "read":
            code, data = cluster.http_req(node, "GET", f"/v1/kv/{key}", headers=hdrs)
        elif kind == "write":
            code, data = cluster.http_req(node, "PUT", f"/v1/kv/{key}", body=str(arg).encode(), headers=hdrs)
        else:
            q = "" if expected is None else f"?expected={urllib.parse.quote(str(expected))}"
            code, data = cluster.http_req(node, "POST", f"/v1/cas/{key}{q}", body=str(arg).encode(), headers=hdrs)

        if code == 409 and "leader" in data:
            node = int(data["leader"])
            continue
        t1 = time.monotonic()
        if code == 200 and data.get("ok"):
            if kind == "read":
                rv = int(data["value"]) if data.get("found") and data.get("value") is not None else None
                return {"invoke": t0, "finish": t1, "kind": "read", "expected": None, "arg": None, "ok": True, "ret_val": rv}
            if kind == "write":
                return {"invoke": t0, "finish": t1, "kind": "write", "expected": None, "arg": arg, "ok": True, "ret_val": arg}
            return {"invoke": t0, "finish": t1, "kind": "cas", "expected": expected, "arg": arg,
                    "ok": bool(data.get("swapped")), "ret_val": None}
        # Timeout / 503 / connection refused -> indeterminate (:info) for mutating ops, clean fail for read
        return {"invoke": t0, "finish": None, "kind": kind, "expected": expected, "arg": arg, "ok": False, "ret_val": None}

    return {"invoke": t0, "finish": None, "kind": kind, "expected": expected, "arg": arg, "ok": False, "ret_val": None}


def wait_converged(cluster: LiveCluster, nodes: list[int], timeout: float = 8.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        digests = []
        commits = []
        statuses = []
        for i in nodes:
            h = cluster.health(i)
            if not h:
                break
            digests.append(h["digest"])
            commits.append(h["commit"])
            statuses.append(h["status"])
        if len(digests) == len(nodes) and len(set(digests)) == 1 and len(set(commits)) == 1 and all(s == "normal" for s in statuses):
            return digests[0]
        time.sleep(0.1)
    states = [(i, cluster.health(i)) for i in nodes]
    raise AssertionError(f"nodes did not converge: {states}")


def main():
    if not os.path.exists(BIN):
        print(f"missing {BIN}; run blood build first", file=sys.stderr)
        sys.exit(1)

    passed = 0
    total = 8
    all_history: list[dict] = []

    cluster = LiveCluster(n=5, shards=1)
    try:
        # 1. Bootstrap & SWIM + VSR replication across 5 live OS processes
        p0 = cluster.wait_ready()
        op1 = run_cas_client_op(cluster, "x", "write", arg=1, client_id=10, req_num=1, target=p0)
        assert op1["ok"] and op1["finish"] is not None, f"initial write failed: {op1}"
        all_history.append(op1)
        op2 = run_cas_client_op(cluster, "x", "read", client_id=11, req_num=1, target=p0)
        assert op2["ok"] and op2["ret_val"] == 1, f"initial read failed: {op2}"
        all_history.append(op2)
        dig = wait_converged(cluster, [0, 1, 2, 3, 4])
        # Wait briefly for SWIM gossip to see all 5 nodes alive
        time.sleep(0.6)
        h0 = cluster.health(p0)
        assert h0 is not None and len(h0["alive_peers"]) == 5, f"SWIM alive_peers={h0}"
        print(f"[PASS] jepsen:5node_bootstrap_swim_and_vsr -- primary={p0} alive={h0['alive_peers']} digest={dig[:16]}...")
        passed += 1

        # 2. Leader SIGKILL + concurrent CAS workload + WAL restart & VSR Recovery
        leader = cluster.find_primary()
        assert leader is not None
        cluster.kill_node(leader)

        # Wait for automatic VSR view change on remaining 4 nodes!
        deadline = time.time() + 6.0
        new_leader = None
        while time.time() < deadline:
            nl = cluster.find_primary(exclude={leader})
            if nl is not None:
                new_leader = nl
                break
            time.sleep(0.1)
        assert new_leader is not None and new_leader != leader, "cluster did not elect new primary after SIGKILL"

        # Concurrent CAS storm from 4 client threads against surviving 4-node cluster
        storm_ops: list[dict] = []
        storm_lock = threading.Lock()
        def worker(wid: int):
            local_req = 1
            for val in (2, 3, 4):
                exp = val - 1
                res = run_cas_client_op(cluster, "x", "cas", arg=val, expected=exp,
                                        client_id=100 + wid, req_num=local_req, target=new_leader)
                res["process"] = wid
                local_req += 1
                with storm_lock:
                    storm_ops.append(res)
                rres = run_cas_client_op(cluster, "x", "read", client_id=200 + wid, req_num=local_req, target=new_leader)
                rres["process"] = wid
                local_req += 1
                with storm_lock:
                    storm_ops.append(rres)

        threads = [threading.Thread(target=worker, args=(w,)) for w in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        all_history.extend(storm_ops)

        # Restart killed leader from its WAL -> must recover via VSR Recovery!
        cluster.start_node(leader)
        dig2 = wait_converged(cluster, [0, 1, 2, 3, 4], timeout=10.0)
        assert check_cas_linearizable(all_history, initial=None), "NON-LINEARIZABLE history after leader SIGKILL!"
        print(f"[PASS] jepsen:leader_sigkill_concurrent_cas_and_recovery -- killed={leader} new_primary={new_leader} ops={len(storm_ops)} linearizable=True digest={dig2[:16]}...")
        passed += 1

        # 3. Asymmetric network partition isolating current leader + stale-leader read rejection!
        old_leader = cluster.find_primary()
        assert old_leader is not None
        cluster.mesh.isolate(old_leader)

        # Wait for majority (4 nodes) to view-change AND old leader's read lease to expire (>600ms)
        time.sleep(1.2)
        maj_leader = None
        deadline = time.time() + 6.0
        while time.time() < deadline:
            ml = cluster.find_primary(exclude={old_leader})
            if ml is not None:
                maj_leader = ml
                break
            time.sleep(0.1)
        assert maj_leader is not None and maj_leader != old_leader, "majority did not elect new primary during partition"

        # Commit a new write (99) on the majority side
        w_maj = run_cas_client_op(cluster, "x", "write", arg=99, client_id=300, req_num=1, target=maj_leader)
        assert w_maj["ok"], f"majority write failed: {w_maj}"
        all_history.append(w_maj)

        # Explicitly send a Read directly to the ISOLATED old leader -> MUST NOT return stale value!
        stale_code, stale_body = cluster.http_req(old_leader, "GET", "/v1/kv/x", timeout=4.0)
        assert stale_code in (409, 503), f"STALE LEADER SERVED DATA DURING PARTITION! code={stale_code} body={stale_body}"

        # Heal partition -> all 5 nodes converge to value 99 & identical digest
        cluster.mesh.heal_all()
        dig3 = wait_converged(cluster, [0, 1, 2, 3, 4], timeout=10.0)
        r_after = run_cas_client_op(cluster, "x", "read", client_id=301, req_num=1, target=maj_leader)
        assert r_after["ok"] and r_after["ret_val"] == 99, f"read after heal failed: {r_after}"
        all_history.append(r_after)
        assert check_cas_linearizable(all_history, initial=None), "NON-LINEARIZABLE history across partition!"
        print(f"[PASS] jepsen:leader_partition_stale_read_blocked_and_heal -- isolated={old_leader} stale_http={stale_code} new_primary={maj_leader} linearizable=True digest={dig3[:16]}...")
        passed += 1

        # 4. SIGSTOP / SIGCONT pause nemesis (2 nodes frozen simultaneously, including leader)
        cur_p = cluster.find_primary()
        assert cur_p is not None
        victim2 = (cur_p + 1) % 5
        cluster.pause_node(cur_p)
        cluster.pause_node(victim2)
        time.sleep(1.2)
        p_during = None
        deadline = time.time() + 6.0
        while time.time() < deadline:
            cand = cluster.find_primary(exclude={cur_p, victim2})
            if cand is not None:
                p_during = cand
                break
            time.sleep(0.1)
        assert p_during is not None, f"surviving 3 nodes did not elect leader while 2 nodes SIGSTOPped: states={[(i, cluster.health(i)) for i in range(5) if i not in (cur_p, victim2)]}"
        c_ok = run_cas_client_op(cluster, "x", "cas", arg=100, expected=99, client_id=400, req_num=1, target=p_during)
        assert c_ok["ok"], f"CAS during SIGSTOP failed: {c_ok}"
        all_history.append(c_ok)
        cluster.resume_node(cur_p)
        cluster.resume_node(victim2)
        dig4 = wait_converged(cluster, [0, 1, 2, 3, 4], timeout=10.0)
        assert check_cas_linearizable(all_history, initial=None), "NON-LINEARIZABLE history across SIGSTOP/SIGCONT!"
        print(f"[PASS] jepsen:sigstop_2nodes_cas_and_sigcont_heal -- paused=[{cur_p},{victim2}] primary={p_during} linearizable=True digest={dig4[:16]}...")
        passed += 1

        # 5. Real on-disk WAL bit-flip corruption -> Protocol-Aware Recovery (PAR) self-heal!
        corrupt_node = (p_during + 2) % 5
        cluster.kill_node(corrupt_node)
        wal_path = os.path.join(cluster.data_dirs[corrupt_node], "shard_0.wal")
        assert os.path.exists(wal_path), f"WAL file missing at {wal_path}"
        with open(wal_path, "r+b") as wf:
            raw = bytearray(wf.read())
            assert len(raw) > 32, f"WAL unexpectedly small: {len(raw)}"
            # Flip a byte inside record 1's payload (after 20-byte BPWL header)
            raw[24] ^= 0xFF
            wf.seek(0)
            wf.write(raw)
        # Restart corrupted node -> WAL detects CRC mismatch -> PAR + Recovery heals from peers!
        cluster.start_node(corrupt_node)
        dig5 = wait_converged(cluster, [0, 1, 2, 3, 4], timeout=10.0)
        hc = cluster.health(corrupt_node)
        assert hc is not None and hc["digest"] == dig5 and hc["status"] == "normal"
        print(f"[PASS] jepsen:real_disk_wal_bitflip_par_self_heal -- node={corrupt_node} wal_bytes={len(raw)} healed_digest={dig5[:16]}...")
        passed += 1

        # Export Jepsen-compatible EDN history for Clojure Knossos verification
        edn_path = os.path.join(ROOT, "jepsen", "histories", "latest.edn")
        export_jepsen_edn(all_history, edn_path)
    finally:
        cluster.close()

    # 6. Multi-VSR (3 nodes x 4 virtual shards) rotating primaries + sorted multi-shard prefix listing
    mcluster = LiveCluster(n=3, shards=4)
    try:
        mcluster.wait_ready()
        time.sleep(0.3)
        for idx, (k, v) in enumerate([("b4/z.bin", "z"), ("b4/a.bin", "a"), ("b4/m.bin", "m"), ("other/x", "x")], start=1):
            res = None
            for _retry in range(8):
                res = run_cas_client_op(mcluster, k, "write", arg=v, client_id=500, req_num=idx)
                if res["ok"]:
                    break
                time.sleep(0.15)
            assert res is not None and res["ok"], f"multivsr write {k} failed: {res}"
        time.sleep(0.4)
        code, listing = mcluster.http_req(0, "GET", "/v1/list?prefix=b4/&limit=10")
        assert code == 200 and listing.get("ok"), f"list failed: {code} {listing}"
        keys = [item["key"] for item in listing["items"]]
        assert keys == ["b4/a.bin", "b4/m.bin", "b4/z.bin"], f"unexpected sorted list: {keys}"
        print(f"[PASS] jepsen:multivsr_3node_4shards_and_sorted_list -- keys={keys}")
        passed += 1
    finally:
        mcluster.close()

    # 7. Security Hardening: fault-injection 403 default, --cluster-token 401/200, and 431 header cap
    sec_tmp = tempfile.mkdtemp(prefix="bp_sec_")
    sec_hp = free_port()
    sec_pp = free_port()
    sec_cfg = os.path.join(sec_tmp, "node.toml")
    with open(sec_cfg, "w") as f:
        f.write(
            f'[node]\nid = 0\nhttp = "127.0.0.1:{sec_hp}"\npeer = "127.0.0.1:{sec_pp}"\n'
            f'data_dir = "{os.path.join(sec_tmp, "d0")}"\nshards = 1\nsync_wal = false\n'
            f'[security]\ncluster_token = "s3cr3t-cluster-key"\nenable_fault_injection = false\n'
        )
    sec_proc = subprocess.Popen([BIN, "node", "--config", sec_cfg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{sec_hp}/health", timeout=1.0) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.05)

        # Missing token -> 401 Unauthorized!
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{sec_hp}/v1/kv/foo", timeout=2.0)
            raise AssertionError("unauthenticated GET should fail 401")
        except urllib.error.HTTPError as e:
            assert e.code == 401, f"expected 401, got {e.code}"

        # Valid X-Cluster-Token -> 200 OK!
        req_put = urllib.request.Request(
            f"http://127.0.0.1:{sec_hp}/v1/kv/foo",
            data=b"bar",
            method="PUT",
            headers={"X-Cluster-Token": "s3cr3t-cluster-key"},
        )
        with urllib.request.urlopen(req_put, timeout=2.0) as r:
            assert r.status == 200

        # /v1/admin/corrupt disabled by default -> 403 Forbidden even with valid token!
        req_cor = urllib.request.Request(
            f"http://127.0.0.1:{sec_hp}/v1/admin/corrupt?shard=0&op=1",
            method="POST",
            headers={"X-Cluster-Token": "s3cr3t-cluster-key"},
        )
        try:
            urllib.request.urlopen(req_cor, timeout=2.0)
            raise AssertionError("/v1/admin/corrupt should return 403 by default")
        except urllib.error.HTTPError as e:
            assert e.code == 403, f"expected 403, got {e.code}"

        # Oversized HTTP headers (>16 KiB) -> 431 Request Header Fields Too Large!
        with socket.create_connection(("127.0.0.1", sec_hp), timeout=2.0) as sock:
            sock.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\nX-Pad: " + b"A" * 20000 + b"\r\n\r\n")
            resp_raw = sock.recv(512)
            assert b"431 " in resp_raw, f"expected 431, got {resp_raw!r}"

        print("[PASS] security:toml_config_cluster_token_401_fault_gate_403_and_header_cap_431 -- verified=True")
        passed += 1
    finally:
        sec_proc.kill()
        sec_proc.wait(timeout=3)
        shutil.rmtree(sec_tmp, ignore_errors=True)

    # 8. Live Snapshot Compaction + BLAKE3-verified InstallSnapshot catch-up on wiped rejoining node!
    snap_cluster = LiveCluster(n=3, shards=1)
    try:
        snap_cluster.wait_ready()
        time.sleep(0.3)
        p0 = snap_cluster.find_primary()
        assert p0 is not None
        for idx in range(1, 25):
            r = run_cas_client_op(snap_cluster, f"sk{idx}", "write", arg=f"sv{idx}", client_id=800, req_num=idx, target=p0)
            assert r["ok"], f"snap write {idx} failed: {r}"
        wait_converged(snap_cluster, [0, 1, 2], timeout=6.0)

        # Trigger compaction via /v1/admin/snapshot on primary -> verifies shard_0.snap written & log_in_memory == 0!
        code, snap_resp = snap_cluster.http_req(p0, "POST", "/v1/admin/snapshot")
        assert code == 200 and snap_resp.get("compacted_shards") == 1, f"snapshot failed: {code} {snap_resp}"
        hp0 = snap_cluster.health(p0)
        assert hp0 is not None and hp0["snapshot_op"] >= 24 and hp0["log_in_memory"] == 0, hp0
        assert os.path.exists(os.path.join(snap_cluster.data_dirs[p0], "shard_0.snap"))

        # Kill node 2, WIPE its data dir completely, write 2 more keys, then restart node 2 -> must catch up via InstallSnapshot!
        victim = (p0 + 2) % 3
        snap_cluster.kill_node(victim)
        shutil.rmtree(snap_cluster.data_dirs[victim], ignore_errors=True)
        os.makedirs(snap_cluster.data_dirs[victim], exist_ok=True)
        for idx in (25, 26):
            r = run_cas_client_op(snap_cluster, f"sk{idx}", "write", arg=f"sv{idx}", client_id=800, req_num=idx, target=p0)
            assert r["ok"]

        snap_cluster.start_node(victim)
        dig_snap = wait_converged(snap_cluster, [0, 1, 2], timeout=10.0)
        hv = snap_cluster.health(victim)
        assert hv is not None and hv["snapshots_installed"] >= 1 and hv["digest"] == dig_snap, hv
        print(f"[PASS] jepsen:live_snapshot_compaction_and_install_snapshot_catchup -- snap_op={hp0['snapshot_op']} victim_installed={hv['snapshots_installed']} digest={dig_snap[:16]}...")
        passed += 1
    finally:
        snap_cluster.close()

    print(f"\nSummary: {passed}/{total} live multi-node Jepsen, Security, Snapshot & PAR probes passed (strictly linearizable!)")
    if passed != total:
        sys.exit(1)


if __name__ == "__main__":
    main()
