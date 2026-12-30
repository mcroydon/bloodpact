#!/usr/bin/env python3
"""
bloodpact v0.3.0 Peer mTLS 1.3 + OpenTelemetry OTLP/HTTP Probe.

Verifies:
  1. 3-node Multi-VSR cluster communicating over pure-Blood Peer mTLS 1.3
     (--peer-ca / --peer-cert / --peer-key) elects a leader and commits PUT/GET/CAS.
  2. Untrusted rogue peer connecting to the mTLS peer port is rejected.
  3. W3C traceparent is extracted and echoed, and OTLP/HTTP JSON spans are
     exported to OTEL_EXPORTER_OTLP_ENDPOINT.
"""

import http.client
import http.server
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_ssl(args):
    p = subprocess.run(["openssl"] + args, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"openssl {' '.join(args)} failed: {p.stderr}")


def make_ca_and_certs(d, prefix="ca"):
    ca_key_raw = os.path.join(d, f"{prefix}_raw.key")
    ca_key = os.path.join(d, f"{prefix}.key")
    ca_crt = os.path.join(d, f"{prefix}.crt")
    ca_cfg = os.path.join(d, f"{prefix}.cnf")
    with open(ca_cfg, "w") as f:
        f.write(
            "[req]\ndistinguished_name=dn\nx509_extensions=v3_ca\nprompt=no\n"
            f"[dn]\nCN={prefix}\n"
            "[v3_ca]\nbasicConstraints=critical,CA:TRUE\n"
            "keyUsage=critical,keyCertSign,cRLSign\n"
            "subjectKeyIdentifier=hash\n"
        )
    run_ssl(["genpkey", "-algorithm", "ED25519", "-out", ca_key])
    run_ssl(["req", "-x509", "-new", "-key", ca_key, "-days", "2", "-config", ca_cfg, "-out", ca_crt])

    def issue(name):
        key = os.path.join(d, f"{name}.key")
        csr = os.path.join(d, f"{name}.csr")
        crt = os.path.join(d, f"{name}.crt")
        ext = os.path.join(d, f"{name}.ext")
        with open(ext, "w") as f:
            f.write(
                "basicConstraints=CA:FALSE\n"
                "keyUsage=digitalSignature\n"
                "extendedKeyUsage=serverAuth,clientAuth\n"
                "subjectKeyIdentifier=hash\n"
                "authorityKeyIdentifier=keyid,issuer\n"
                "subjectAltName=DNS:localhost,DNS:bloodpact-peer,IP:127.0.0.1\n"
            )
        run_ssl(["genpkey", "-algorithm", "ED25519", "-out", key])
        run_ssl(["req", "-new", "-key", key, "-subj", f"/CN={name}", "-out", csr])
        run_ssl(["x509", "-req", "-days", "2", "-in", csr, "-CA", ca_crt, "-CAkey", ca_key, "-CAcreateserial", "-extfile", ext, "-out", crt])
        return crt, key

    return ca_crt, issue


def http_req(port, method, path, body=b"", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
    hdrs = dict(headers or {})
    if body:
        hdrs.setdefault("Content-Length", str(len(body)))
    c.request(method, path, body=body, headers=hdrs)
    r = c.getresponse()
    data = r.read()
    resp_hdrs = {k.lower(): v for k, v in r.getheaders()}
    c.close()
    return r.status, resp_hdrs, data


def wait_leader(http_ports, timeout=10.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        ready_count = 0
        best_view = -1
        leader = None
        for idx, pt in enumerate(http_ports):
            try:
                st, _, body = http_req(pt, "GET", "/health")
                if st == 200:
                    ready_count += 1
                    j = json.loads(body.decode("utf-8"))
                    v = int(j.get("view", 0))
                    if j.get("is_primary") is True and j.get("status") == "normal" and len(j.get("alive_peers", [])) >= 2:
                        if v > best_view:
                            best_view = v
                            leader = (idx, pt)
            except Exception:
                pass
        if ready_count == len(http_ports) and leader is not None:
            return leader
        time.sleep(0.1)
    return None, None


def main():
    if len(sys.argv) < 2:
        print("usage: mtls_otel_probe.py <bloodpact-bin>", file=sys.stderr)
        sys.exit(2)
    bin_path = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="bp_mtls_otel_")
    procs = []
    results = []

    def check(name, cond, detail=""):
        results.append((name, cond, detail))
        print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""))

    collected = []

    class OtlpHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            ln = int(self.headers.get("Content-Length", "0"))
            b = self.rfile.read(ln)
            if self.path == "/v1/traces":
                collected.append(json.loads(b.decode("utf-8")))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    col_port = free_port()
    col_srv = http.server.ThreadingHTTPServer(("127.0.0.1", col_port), OtlpHandler)
    threading.Thread(target=col_srv.serve_forever, daemon=True).start()

    try:
        ca_crt, issue = make_ca_and_certs(tmp, "cluster-ca")
        rogue_ca_crt, rogue_issue = make_ca_and_certs(tmp, "rogue-ca")
        rogue_crt, _ = rogue_issue("rogue-node")

        http_ports = [free_port() for _ in range(3)]
        peer_ports = [free_port() for _ in range(3)]
        peers_arg = ",".join(f"{i}=127.0.0.1:{peer_ports[i]}" for i in range(3))
        http_peers_arg = ",".join(f"{i}=127.0.0.1:{http_ports[i]}" for i in range(3))

        env = os.environ.copy()
        env["OTEL_EXPORTER_OTLP_ENDPOINT"] = f"http://127.0.0.1:{col_port}/v1/traces"
        env["OTEL_SERVICE_NAME"] = "bloodpact-mtls-probe"

        for i in range(3):
            crt, key = issue(f"node{i}")
            p = subprocess.Popen(
                [
                    bin_path, "node",
                    "--id", str(i),
                    "--http", f"127.0.0.1:{http_ports[i]}",
                    "--peer", f"127.0.0.1:{peer_ports[i]}",
                    "--peers", peers_arg,
                    "--http-peers", http_peers_arg,
                    "--data", os.path.join(tmp, f"d{i}"),
                    "--shards", "1",
                    "--no-sync",
                    "--peer-ca", ca_crt,
                    "--peer-cert", crt,
                    "--peer-key", key,
                    "--peer-sni", "localhost",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            procs.append(p)

        leader_idx, leader_port = wait_leader(http_ports, timeout=12.0)
        check("mtls:3node_cluster_elects_primary", leader_port is not None, f"leader=n{leader_idx} port={leader_port}")
        if leader_port is None:
            for i, p in enumerate(procs):
                p.terminate()
                out, err = p.communicate(timeout=2)
                print(f"--- n{i} stderr ---\n{err.decode('utf-8', 'replace')[:600]}")
            sys.exit(1)

        # 1. Commit PUT + GET + CAS through mTLS VSR quorum with W3C traceparent
        trace_id = "abcdef0123456789abcdef0123456789"
        parent_id = "0123456789abcdef"
        in_tp = f"00-{trace_id}-{parent_id}-01"

        for _ in range(6):
            st_put, hdr_put, body_put = http_req(
                leader_port, "PUT", "/v1/kv/mtls-key",
                body=b"hello-mtls-quorum",
                headers={"traceparent": in_tp},
            )
            if st_put == 200:
                break
            if st_put == 409:
                try:
                    lh = json.loads(body_put.decode("utf-8")).get("leader_http", "")
                    if ":" in lh:
                        leader_port = int(lh.rsplit(":", 1)[1])
                        continue
                except Exception:
                    pass
            time.sleep(0.3)
            li2, lp2 = wait_leader(http_ports, timeout=5.0)
            if lp2 is not None:
                leader_idx, leader_port = li2, lp2
        st_get, _, body_get = http_req(leader_port, "GET", "/v1/kv/mtls-key")
        get_val = json.loads(body_get.decode("utf-8")).get("value") if st_get == 200 else None
        check(
            "mtls:vsr_quorum_put_and_get",
            st_put == 200 and st_get == 200 and get_val == "hello-mtls-quorum",
            f"put={st_put} get={st_get} val={get_val!r}",
        )

        # Verify CAS commits across the 3-node mTLS VSR quorum
        st_cas, _, body_cas = http_req(
            leader_port, "POST", "/v1/cas/mtls-key?expected=hello-mtls-quorum",
            body=b"cas-v2",
        )
        st_get2, _, body_get2 = http_req(leader_port, "GET", "/v1/kv/mtls-key")
        get_val2 = json.loads(body_get2.decode("utf-8")).get("value") if st_get2 == 200 else None
        check(
            "mtls:vsr_quorum_cas_roundtrip",
            st_cas == 200 and st_get2 == 200 and get_val2 == "cas-v2",
            f"cas={st_cas} get2={st_get2} val2={get_val2!r}",
        )

        # 2. Rogue peer connecting to mTLS peer port with untrusted CA cert must be rejected!
        ctx = ssl.create_default_context(cafile=ca_crt)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        with open(rogue_crt, "rb") as f:
            rogue_pem = f.read()
        # Extract DER of rogue cert
        rogue_der = ssl.PEM_cert_to_DER_cert(rogue_pem.decode("ascii"))
        rejected = False
        detail = ""
        try:
            raw = socket.create_connection(("127.0.0.1", peer_ports[0]), timeout=3.0)
            tls_sock = ctx.wrap_socket(raw, server_hostname="localhost")
            tls_sock.settimeout(2.5)
            banner = tls_sock.recv(256)
            if banner.startswith(b"MTLS1 "):
                fake_sig = b"\x00" * 64
                auth_hdr = f"AUTH1 {len(rogue_der)} {len(fake_sig)}\n".encode("ascii")
                tls_sock.sendall(auth_hdr + rogue_der + fake_sig)
                try:
                    resp = tls_sock.recv(64)
                    rejected = (resp == b"") or (not resp.startswith(b"OK"))
                    detail = f"banner={banner[:12]!r} resp={resp!r}"
                except (ssl.SSLError, ConnectionResetError, BrokenPipeError, OSError) as e:
                    rejected = True
                    detail = f"closed={type(e).__name__}"
            else:
                detail = f"unexpected_banner={banner!r}"
            tls_sock.close()
        except Exception as e:
            detail = f"exc={e}"
        check("mtls:rogue_untrusted_peer_rejected", rejected, detail)

        # 3. Verify OTLP/HTTP JSON span delivered to collector with matching traceId
        got_span = None
        t0 = time.monotonic()
        while time.monotonic() - t0 < 4.5:
            for batch in list(collected):
                for rs in batch.get("resourceSpans", []):
                    for ss in rs.get("scopeSpans", []):
                        for sp in ss.get("spans", []):
                            if sp.get("traceId", "").lower() == trace_id:
                                got_span = sp
                                break
            if got_span is not None:
                break
            time.sleep(0.1)

        check(
            "otel:traceparent_and_otlp_span_exported",
            got_span is not None and got_span.get("parentSpanId", "").lower() == parent_id,
            f"span={got_span.get('name') if got_span else None} batches={len(collected)}",
        )

        # 4. Verify HTTP/2 (h2c prior-knowledge) PUT + GET against the Ed25519 mTLS leader
        h2_put = subprocess.run(
            ["curl", "-sS", "--http2-prior-knowledge", "-X", "PUT", "--data-binary", "hello-h2-bloodpact", f"http://127.0.0.1:{leader_port}/v1/kv/h2_probe_key"],
            capture_output=True, text=True, timeout=5,
        )
        h2_get = subprocess.run(
            ["curl", "-sS", "--http2-prior-knowledge", f"http://127.0.0.1:{leader_port}/v1/kv/h2_probe_key"],
            capture_output=True, text=True, timeout=5,
        )
        h2_ok = (
            h2_put.returncode == 0
            and '"ok":true' in h2_put.stdout
            and h2_get.returncode == 0
            and '"value":"hello-h2-bloodpact"' in h2_get.stdout
        )
        check("http2:h2c_kv_put_get_over_ed25519_mtls_cluster", h2_ok, f"put={h2_put.stdout.strip()[:80]} get={h2_get.stdout.strip()[:80]}")
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
        for p in procs:
            try:
                p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        col_srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\nSummary: {passed}/{len(results)} bloodpact v0.3.0 mTLS + OTEL probes passed")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
