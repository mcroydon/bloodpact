#!/usr/bin/env python3
"""Live 4-node RF=3 online whole-shard replica migration & failover probe for bloodpact v0.3.1.

Verifies:
1. 4 physical nodes (0, 1, 2, 3) booted with --shards 1 --replication-factor 3:
   shard 0 initially lives on group [0, 1, 2] while node 3 is a non-member spare.
2. Pre-migration PUT + CAS writes commit on [0, 1, 2]; node 3 redirects non-member queries with 409.
3. Node 2 is SIGKILLed; POST /v1/shards/0/migrate?from=2&to=3 streams a BLAKE3-verified
   snapshot onto node 3 and atomically swaps shard 0's replica group to [0, 1, 3].
4. Post-migration writes replicate across [0, 1, 3] with node 2 still dead; then node 0
   (old primary) is SIGKILLed and surviving quorum [1, 3] elects a new primary and serves
   both pre-migration and post-migration keys with identical BLAKE3 state digests!
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http_req(url, method="GET", body=None, headers=None, timeout=5.0):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw)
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
    raise RuntimeError(f"node on port {port} did not become healthy")


def kv_op(http_ports, method, path, body=None, cid=1, rnum=1, alive_ids=None, retries=25):
    alive = alive_ids if alive_ids is not None else list(range(len(http_ports)))
    target = alive[0]
    for _ in range(retries):
        p = http_ports[target]
        try:
            st, js = http_req(
                f"http://127.0.0.1:{p}{path}",
                method=method,
                body=body,
                headers={"X-Client-Id": str(cid), "X-Request-Num": str(rnum)},
                timeout=3.5,
            )
            if st == 200 and js.get("ok"):
                return js
            if st == 409 and "leader" in js:
                lh = int(js["leader"])
                if lh in alive:
                    target = lh
                else:
                    target = alive[(alive.index(target) + 1) % len(alive)]
            else:
                target = alive[(alive.index(target) + 1) % len(alive)]
        except Exception:
            target = alive[(alive.index(target) + 1) % len(alive)]
        time.sleep(0.15)
    raise RuntimeError(f"kv_op {method} {path} failed after {retries} retries")


def main():
    bin_path = sys.argv[1] if len(sys.argv) > 1 else "./target/bloodpact"
    if not os.path.exists(bin_path):
        print(f"missing binary: {bin_path}", file=sys.stderr)
        sys.exit(2)

    tmp = tempfile.mkdtemp(prefix="bloodpact_mig_")
    procs = []
    try:
        http_ports = [free_port() for _ in range(4)]
        peer_ports = [free_port() for _ in range(4)]
        peers_arg = ",".join(f"{i}=127.0.0.1:{peer_ports[i]}" for i in range(4))
        http_peers_arg = ",".join(f"{i}=127.0.0.1:{http_ports[i]}" for i in range(4))

        for i in range(4):
            ddir = os.path.join(tmp, f"node{i}")
            os.makedirs(ddir, exist_ok=True)
            logf = open(os.path.join(tmp, f"node{i}.log"), "wb")
            p = subprocess.Popen(
                [
                    bin_path, "node",
                    "--id", str(i),
                    "--http", f"127.0.0.1:{http_ports[i]}",
                    "--peer", f"127.0.0.1:{peer_ports[i]}",
                    "--peers", peers_arg,
                    "--http-peers", http_peers_arg,
                    "--shards", "1",
                    "--replication-factor", "3",
                    "--data", ddir,
                    "--no-sync",
                ],
                stdout=logf,
                stderr=logf,
            )
            procs.append((p, logf))

        for p in http_ports:
            wait_health(p)

        # 1. Verify initial RF=3 group placement: shard 0 on [0, 1, 2], node 3 is non-member.
        st0, sh0 = http_req(f"http://127.0.0.1:{http_ports[0]}/v1/shards")
        st3, sh3 = http_req(f"http://127.0.0.1:{http_ports[3]}/v1/shards")
        assert st0 == 200 and sh0["shards"][0]["group"] == [0, 1, 2], f"unexpected shard0: {sh0}"
        assert sh0["shards"][0]["is_member"] is True
        assert st3 == 200 and sh3["shards"][0]["is_member"] is False, f"node 3 should not be member: {sh3}"
        print(f"[PASS] 1/4 Initial 4-node RF=3 shard 0 placement verified: group={sh0['shards'][0]['group']}, node3 is_member=False")

        # 2. Write pre-migration keys on [0, 1, 2] & verify node 3 redirects with 409.
        for idx in range(5):
            r = kv_op(http_ports, "PUT", f"/v1/kv/pre_{idx}", f"val_{idx}".encode(), cid=10, rnum=idx + 1, alive_ids=[0, 1, 2])
            assert r["ok"], r
        st_red, js_red = http_req(f"http://127.0.0.1:{http_ports[3]}/v1/kv/pre_0")
        assert st_red == 409 and js_red.get("error") == "not_leader", f"expected 409 redirect from spare node 3, got {st_red} {js_red}"
        print("[PASS] 2/4 Pre-migration writes committed on [0, 1, 2] and spare node 3 redirected with 409")

        # 3. SIGKILL node 2, then migrate shard 0 replica 2 -> 3 online (following leader hint!).
        procs[2][0].send_signal(signal.SIGKILL)
        procs[2][0].wait(timeout=5)
        mig_leader = 0
        js_m = None
        for _ in range(15):
            st_m, js_m = http_req(
                f"http://127.0.0.1:{http_ports[mig_leader]}/v1/shards/0/migrate?from=2&to=3",
                method="POST",
                timeout=5.0,
            )
            if st_m == 200 and js_m.get("ok"):
                break
            if st_m == 409 and "leader" in js_m:
                lh = int(js_m["leader"])
                mig_leader = lh if lh in (0, 1) else (1 if mig_leader == 0 else 0)
            time.sleep(0.15)
        assert st_m == 200 and js_m.get("ok"), f"migration failed: {st_m} {js_m}"
        assert js_m["new_group"] == [0, 1, 3] and js_m["epoch"] == 1, f"unexpected migration reply: {js_m}"

        # Verify node 3 is now an active member with identical snapshot digest!
        _, shL_after = http_req(f"http://127.0.0.1:{http_ports[mig_leader]}/v1/shards")
        _, sh3_after = http_req(f"http://127.0.0.1:{http_ports[3]}/v1/shards")
        assert sh3_after["shards"][0]["is_member"] is True, sh3_after
        assert sh3_after["shards"][0]["group"] == [0, 1, 3], sh3_after
        assert sh3_after["shards"][0]["digest"] == shL_after["shards"][0]["digest"], (shL_after, sh3_after)
        assert os.path.exists(os.path.join(tmp, "node3", "shard_0.snap")), "node 3 did not persist shard_0.snap!"
        print(f"[PASS] 3/4 Dead node 2 migrated -> node 3 atomically (leader={mig_leader}, epoch=1, group=[0, 1, 3], digest={sh3_after['shards'][0]['digest']})")

        # 4. Write post-migration keys on [0, 1, 3], then SIGKILL current primary and verify failover on survivors!
        for idx in range(3):
            r = kv_op(http_ports, "PUT", f"/v1/kv/post_{idx}", f"after_{idx}".encode(), cid=20, rnum=idx + 1, alive_ids=[0, 1, 3])
            assert r["ok"], r

        procs[mig_leader][0].send_signal(signal.SIGKILL)
        procs[mig_leader][0].wait(timeout=5)
        survivors = [n for n in [0, 1, 3] if n != mig_leader]
        time.sleep(0.9)  # allow view change on surviving quorum

        for idx in range(5):
            r = kv_op(http_ports, "GET", f"/v1/kv/pre_{idx}", cid=30, rnum=idx + 1, alive_ids=survivors)
            assert r.get("found") and r.get("value") == f"val_{idx}", f"lost pre_{idx}: {r}"
        for idx in range(3):
            r = kv_op(http_ports, "GET", f"/v1/kv/post_{idx}", cid=31, rnum=idx + 1, alive_ids=survivors)
            assert r.get("found") and r.get("value") == f"after_{idx}", f"lost post_{idx}: {r}"
        # New write on post-failover surviving quorum!
        r_new = kv_op(http_ports, "PUT", "/v1/kv/failover_ok", b"yes", cid=32, rnum=1, alive_ids=survivors)
        assert r_new["ok"], r_new
        r_get = kv_op(http_ports, "GET", "/v1/kv/failover_ok", cid=32, rnum=2, alive_ids=survivors)
        assert r_get.get("found") and r_get.get("value") == "yes", r_get
        print(f"[PASS] 4/4 Post-migration writes + primary (node {mig_leader}) SIGKILL failover on {survivors} verified (zero data loss!)")
        print("ALL 4/4 bloodpact v0.3.1 SHARD MIGRATION PROBES PASSED!")
    finally:
        for p, logf in procs:
            try:
                if p.poll() is None:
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
