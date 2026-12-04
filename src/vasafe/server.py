"""Real-time audit service (stdlib only).

POST /v1/audit          body: one call JSON          -> CallAudit JSON
POST /v1/audit/batch    body: {"calls": [...]}       -> list of CallAudit
GET  /healthz
GET  /metrics           Prometheus text exposition
Each audited call also feeds the live Monitor (SPRT / pages)."""
from __future__ import annotations

import json
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .engine import Auditor
from .models import Call
from .monitor import Monitor
from .policy import load_policy


def make_server(policy_path: str, host: str = "0.0.0.0", port: int = 8080):
    policy = load_policy(policy_path)
    auditor = Auditor(policy)
    monitor = Monitor(policy)
    lock = threading.Lock()
    counters = Counter()
    lat = []

    class H(BaseHTTPRequestHandler):
        def _send(self, code, obj, ctype="application/json"):
            body = obj if isinstance(obj, (bytes, str)) else json.dumps(obj)
            body = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

        def _audit(self, d):
            a = auditor.audit_call(Call.from_dict(d))
            with lock:
                counters["calls_total"] += 1
                counters["violating_calls_total"] += bool(a.violations)
                for v in a.violations:
                    counters[f'violations_total{{invariant="{v.invariant_id}",severity="{v.severity}"}}'] += 1
                lat.append(a.audit_ms)
                del lat[:-10000]
                n_before = len(monitor.alerts)
                if a.started_at:
                    monitor.observe(a)
                new_alerts = [x.to_dict() for x in monitor.alerts[n_before:]]
            out = a.to_dict()
            out["alerts"] = new_alerts
            return out

        def do_GET(self):
            if self.path == "/healthz":
                return self._send(200, {"status": "ok", "policy": policy.name, "version": policy.version})
            if self.path == "/metrics":
                lines = [f"vasafe_{k} {v}" for k, v in sorted(counters.items())]
                if lat:
                    s = sorted(lat)
                    lines.append(f'vasafe_audit_ms{{quantile="0.5"}} {s[len(s) // 2]:.4f}')
                    lines.append(f'vasafe_audit_ms{{quantile="0.99"}} {s[int(len(s) * 0.99) - 1]:.4f}')
                lines.append(f"vasafe_alerts_total {len(monitor.alerts)}")
                return self._send(200, "\n".join(lines) + "\n", "text/plain; version=0.0.4")
            self._send(404, {"error": "not found"})

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", 0))
                d = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/v1/audit":
                    return self._send(200, self._audit(d))
                if self.path == "/v1/audit/batch":
                    return self._send(200, [self._audit(c) for c in d.get("calls", [])])
                self._send(404, {"error": "not found"})
            except (KeyError, ValueError, TypeError) as e:
                self._send(400, {"error": f"bad request: {e}"})

    return ThreadingHTTPServer((host, port), H)


def serve(policy_path: str, host: str, port: int):
    srv = make_server(policy_path, host, port)
    print(f"vasafe audit service on http://{host}:{port}  (POST /v1/audit, GET /metrics)")
    srv.serve_forever()
