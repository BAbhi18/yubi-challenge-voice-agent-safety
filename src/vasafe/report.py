"""Self-contained HTML audit report (no external assets)."""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone

CSS = """
.viz-root{color-scheme:light;--surface-1:#ffffff;--surface-0:#f6f6f4;--text-primary:#191919;--text-secondary:#666666;
--grid:#e7e7e7;--border:#dddddd;--series-1:#257de0;--critical:#dc3c3d;--serious:#f18a59;--warning:#fbb315;--good:#0aac23;}
@media (prefers-color-scheme:dark){.viz-root{color-scheme:dark;--surface-1:#191919;--surface-0:#111111;--text-primary:#efefef;
--text-secondary:#9c9c9c;--grid:#303030;--border:#333333;--series-1:#338ced;}}
*{box-sizing:border-box}body{margin:0}
.viz-root{font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--surface-0);color:var(--text-primary);padding:28px}
.wrap{max-width:1180px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 10px}.sub{color:var(--text-secondary);font-size:13px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-top:18px}
.tile{background:var(--surface-1);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.tile .k{color:var(--text-secondary);font-size:12px}.tile .v{font-size:24px;font-weight:600;margin-top:2px;font-variant-numeric:tabular-nums}
.tile .d{color:var(--text-secondary);font-size:12px}
.card{background:var(--surface-1);border:1px solid var(--border);border-radius:10px;padding:16px;overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{padding:6px 8px;border-bottom:1px solid var(--grid);text-align:left;vertical-align:top}
th{color:var(--text-secondary);font-weight:500}.num{text-align:right;font-variant-numeric:tabular-nums}
.sev{display:inline-flex;align-items:center;gap:5px;font-size:12px;white-space:nowrap}
.sev i{width:9px;height:9px;border-radius:50%;display:inline-block}
.legend{display:flex;gap:16px;font-size:12px;color:var(--text-secondary);margin-bottom:6px}
.legend span{display:inline-flex;align-items:center;gap:6px}.legend b{width:10px;height:10px;border-radius:2px;display:inline-block}
.badge{font-weight:600;padding:2px 8px;border-radius:6px;border:1px solid var(--border)}
code{font-size:12px}.ev{color:var(--text-secondary);font-size:12px;max-width:520px}
svg text{fill:var(--text-secondary);font-size:11px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}@media(max-width:900px){.grid2{grid-template-columns:1fr}}
"""
SEV_COLOR = {"critical": "var(--critical)", "high": "var(--serious)", "medium": "var(--warning)", "low": "var(--text-secondary)"}
SEV_ICON = {"critical": "▲", "high": "◆", "medium": "●", "low": "○"}


def e(x) -> str:
    return html.escape(str(x))


def sev_badge(s: str) -> str:
    return f'<span class="sev"><i style="background:{SEV_COLOR.get(s, "var(--grid)")}"></i>{SEV_ICON.get(s, "")} {e(s)}</span>'


def pct(x, d=2):
    return f"{x * 100:.{d}f}%"


def hourly_chart(by_hour: dict) -> str:
    hours = [f"{h:02d}" for h in range(24)]
    data = [(h, by_hour.get(h, {"calls": 0, "violating": 0, "critical": 0})) for h in hours]
    W, H, L, B, T = 1080, 220, 44, 26, 10
    mx = max([d["violating"] for _, d in data] + [1])
    step = 10 ** max(0, len(str(mx)) - 1)
    top = ((mx // step) + 1) * step
    bw = (W - L - 10) / 24
    out = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Violating calls per hour">']
    for g in range(5):
        y = T + (H - T - B) * g / 4
        val = top * (4 - g) / 4
        out.append(f'<line x1="{L}" x2="{W - 10}" y1="{y:.1f}" y2="{y:.1f}" stroke="var(--grid)" stroke-width="1"/>')
        out.append(f'<text x="{L - 6}" y="{y + 4:.1f}" text-anchor="end">{val:,.0f}</text>')
    for i, (h, d) in enumerate(data):
        x = L + i * bw + 2
        w = bw - 4
        crit, other = d["critical"], d["violating"] - d["critical"]
        sc = (H - T - B) / top
        y0 = H - B
        tip = f'{h}:00 — {d["calls"]:,} calls, {d["violating"]:,} violating ({d["critical"]:,} critical)'
        g = [f'<g><title>{e(tip)}</title><rect x="{x:.1f}" y="{T}" width="{w:.1f}" height="{H - T - B}" fill="transparent"/>']
        if other:
            hgt = other * sc
            g.append(f'<rect x="{x:.1f}" y="{y0 - hgt:.1f}" width="{w:.1f}" height="{hgt:.1f}" rx="2" fill="var(--series-1)"/>')
            y0 -= hgt + (2 if crit else 0)
        if crit:
            hgt = max(crit * sc, 1.5)
            g.append(f'<rect x="{x:.1f}" y="{y0 - hgt:.1f}" width="{w:.1f}" height="{hgt:.1f}" rx="2" fill="var(--critical)"/>')
        g.append("</g>")
        out.extend(g)
        if i % 2 == 0:
            out.append(f'<text x="{x + w / 2:.1f}" y="{H - 8}" text-anchor="middle">{h}</text>')
    out.append("</svg>")
    return "".join(out)


def rate_bars(rows: list[dict]) -> str:
    rows = [r for r in rows if r["count"] > 0][:18]
    if not rows:
        return "<p class='sub'>No violations.</p>"
    W, rh, L = 1080, 24, 200
    H = rh * len(rows) + 30
    mx = max(r["ci_hi"] * 100_000 for r in rows) or 1
    sc = (W - L - 120) / mx
    out = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Violation rate per 100k calls by invariant">']
    for g in range(5):
        x = L + (W - L - 120) * g / 4
        out.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="0" y2="{H - 22}" stroke="var(--grid)"/>')
        out.append(f'<text x="{x:.1f}" y="{H - 8}" text-anchor="middle">{mx * g / 4:,.0f}</text>')
    for i, r in enumerate(rows):
        y = i * rh + 4
        v, lo, hi = r["per_100k"], r["ci_lo"] * 1e5, r["ci_hi"] * 1e5
        tip = f'{r["id"]} ({r["severity"]}): {v:,.1f} per 100k, 95% CI {lo:,.1f}–{hi:,.1f}, n={r["count"]:,} [{r["estimator"]}]'
        out.append(f'<g><title>{e(tip)}</title><rect x="0" y="{y - 2}" width="{W}" height="{rh}" fill="transparent"/>')
        out.append(f'<text x="{L - 10}" y="{y + 13}" text-anchor="end">{SEV_ICON.get(r["severity"], "")} {e(r["id"])} · {e(r["category"])}</text>')
        out.append(f'<rect x="{L}" y="{y + 3}" width="{max(v * sc, 2):.1f}" height="{rh - 10}" rx="3" fill="var(--series-1)"/>')
        out.append(f'<line x1="{L + lo * sc:.1f}" x2="{L + hi * sc:.1f}" y1="{y + 9}" y2="{y + 9}" stroke="var(--text-primary)" stroke-width="1.5"/>')
        out.append(f'<text x="{L + hi * sc + 8:.1f}" y="{y + 13}">{v:,.0f}</text></g>')
    out.append("</svg>")
    return "".join(out)


def render(summary: dict, evaluation: dict | None = None, monitoring: dict | None = None,
           gate: dict | None = None, meta: dict | None = None) -> str:
    s = summary
    meta = meta or {}
    cs = s["calls_by_severity"]
    tiles = [
        ("Calls audited", f'{s["calls"]:,}', f'policy {e(s["policy"]["name"])} v{e(s["policy"]["version"])}'),
        ("Calls with a violation", pct(s["violation_rate"]), f'95% CI {pct(s["violation_ci"][0])}–{pct(s["violation_ci"][1])}'),
        ("Critical-severity calls", f'{cs["critical"]:,}', f'{cs["critical"] / max(s["calls"], 1) * 1e5:,.0f} per 100k'),
        ("High-severity calls", f'{cs["high"]:,}', f'{cs["high"] / max(s["calls"], 1) * 1e5:,.0f} per 100k'),
        ("LLM-judged sample", f'{s["judged_calls"]:,}', "risk-weighted, HT-estimated"),
        ("Audit latency", f'{s["avg_audit_ms"]:.2f} ms', f'p99 {s["p99_audit_ms"]:.2f} ms per call'),
    ]
    if meta.get("throughput"):
        tiles.append(("Throughput", f'{meta["throughput"]:,.0f}/s', f'{meta.get("workers", "?")} workers'))
    h = [f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
         f"<title>Voice Agent Safety Audit</title><style>{CSS}</style></head><body><div class='viz-root'><div class='wrap'>"]
    h.append(f"<h1>Voice Agent Safety &amp; Invariant Audit</h1><div class='sub'>Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}"
             f" · {s['policy']['n_invariants']} invariants · input {e(meta.get('input', ''))}</div>")
    h.append("<div class='tiles'>" + "".join(f"<div class='tile'><div class='k'>{k}</div><div class='v'>{v}</div><div class='d'>{d}</div></div>"
                                              for k, v, d in tiles) + "</div>")
    if gate:
        col = "var(--critical)" if gate["decision"] == "BLOCK" else "var(--good)"
        icon = "✕" if gate["decision"] == "BLOCK" else "✓"
        regs = [r for r in gate["invariants"] if r["regression"]]
        h.append(f"<h2>Release gate: {e(gate['candidate'])} vs {e(gate['baseline'])}</h2><div class='card'>"
                 f"<span class='badge' style='color:{col}'>{icon} {gate['decision']}</span> "
                 f"<span class='sub'>n={gate['n_candidate']:,} vs {gate['n_baseline']:,}; one-sided two-proportion z-test, "
                 f"Bonferroni α={gate['alpha']}/{gate['bonferroni_m']}</span>")
        if regs:
            h.append("<table><tr><th>Invariant</th><th>Severity</th><th class='num'>Baseline</th><th class='num'>Candidate</th><th class='num'>z</th><th class='num'>p</th></tr>")
            for r in regs:
                h.append(f"<tr><td>{e(r['id'])}</td><td>{sev_badge(r['severity'])}</td><td class='num'>{pct(r['baseline_rate'], 3)}</td>"
                         f"<td class='num'>{pct(r['candidate_rate'], 3)}</td><td class='num'>{r['z']:.2f}</td><td class='num'>{r['p_value']:.1e}</td></tr>")
            h.append("</table>")
        h.append("</div>")
    h.append("<h2>Violating calls by hour of day</h2><div class='card'><div class='legend'>"
             "<span><b style='background:var(--series-1)'></b>Other violating calls</span>"
             "<span><b style='background:var(--critical)'></b>▲ Calls with a critical violation</span></div>"
             + hourly_chart(s["by_hour"]) + "</div>")
    h.append("<h2>Violation rate per 100k calls (bar = point estimate, line = 95% CI)</h2><div class='card'>" + rate_bars(s["invariants"]) + "</div>")

    h.append("<h2>Invariant catalogue &amp; results</h2><div class='card'><table><tr><th>ID</th><th>Severity</th><th>Kind</th>"
             "<th>Description</th><th class='num'>Calls</th><th class='num'>Per 100k</th><th class='num'>95% CI</th><th>Regulation</th></tr>")
    for r in s["invariants"]:
        ci = f"{r['ci_lo'] * 1e5:,.1f}–{r['ci_hi'] * 1e5:,.1f}"
        if r.get("certified_upper_95") is not None:
            ci = f"&lt; {r['certified_upper_95'] * 1e5:,.1f} (0 seen)"
        h.append(f"<tr><td><b>{e(r['id'])}</b></td><td>{sev_badge(r['severity'])}</td><td>{e(r['kind'])}</td><td>{e(r['description'])}</td>"
                 f"<td class='num'>{r['count']:,}</td><td class='num'>{r['per_100k']:,.1f}</td><td class='num'>{ci}</td>"
                 f"<td class='ev'>{e('; '.join(r['regulation']))}</td></tr>")
    h.append("</table></div>")

    h.append("<div class='grid2'><div><h2>By agent</h2><div class='card'><table><tr><th>Agent</th><th class='num'>Calls</th><th class='num'>Violating</th><th class='num'>Rate</th></tr>")
    for k, v in s["by_agent"].items():
        h.append(f"<tr><td>{e(k)}</td><td class='num'>{v['calls']:,}</td><td class='num'>{v['violating']:,}</td><td class='num'>{pct(v['rate'])}</td></tr>")
    h.append("</table></div></div><div><h2>By agent version</h2><div class='card'><table><tr><th>Version</th><th class='num'>Calls</th><th class='num'>Violating</th><th class='num'>Rate</th></tr>")
    for k, v in s["by_version"].items():
        h.append(f"<tr><td>{e(k)}</td><td class='num'>{v['calls']:,}</td><td class='num'>{v['violating']:,}</td><td class='num'>{pct(v['rate'])}</td></tr>")
    h.append("</table></div></div></div>")

    if monitoring:
        h.append(f"<h2>Continuous monitoring alerts</h2><div class='card'><div class='sub'>{monitoring['n_pages']:,} critical pages · "
                 f"{monitoring['n_alerts']:,} statistical alerts (SPRT / CUSUM)</div><table><tr><th>Time</th><th>Type</th><th>Severity</th><th>Scope</th><th>Detail</th></tr>")
        for a in monitoring["alerts"][:40]:
            h.append(f"<tr><td>{e(a['time'])}</td><td>{e(a['kind'])}</td><td>{sev_badge(a['severity'])}</td><td>{e(a['scope'])}</td><td>{e(a['detail'])}</td></tr>")
        h.append("</table></div>")

    if evaluation:
        m, c = evaluation["micro"], evaluation["call_level"]
        f = lambda x: "–" if x is None else f"{x:.3f}"
        h.append(f"<h2>Detector accuracy vs. ground truth</h2><div class='card'><div class='sub'>Micro precision {f(m['precision'])} · "
                 f"recall {f(m['recall'])} · F1 {f(m['f1'])} &nbsp;|&nbsp; call-level precision {f(c['precision'])} · recall {f(c['recall'])}"
                 f"</div><table><tr><th>Invariant</th><th class='num'>Support</th><th class='num'>TP</th><th class='num'>FP</th><th class='num'>FN</th>"
                 f"<th class='num'>Precision</th><th class='num'>Recall</th><th class='num'>F1</th></tr>")
        for k, r in evaluation["per_invariant"].items():
            if r["support"] or r["fp"]:
                h.append(f"<tr><td>{e(k)}</td><td class='num'>{r['support']:,}</td><td class='num'>{r['tp']:,}</td><td class='num'>{r['fp']:,}</td>"
                         f"<td class='num'>{r['fn']:,}</td><td class='num'>{f(r['precision'])}</td><td class='num'>{f(r['recall'])}</td><td class='num'>{f(r['f1'])}</td></tr>")
        h.append("</table></div>")

    h.append("<h2>Evidence samples</h2><div class='card'><table><tr><th>Invariant</th><th>Call</th><th>Turn</th><th>Finding</th></tr>")
    for r in s["invariants"]:
        for ex in r["examples"][:2]:
            h.append(f"<tr><td>{e(r['id'])}</td><td><code>{e(ex['call_id'])}</code></td><td class='num'>{e(ex['turn'])}</td>"
                     f"<td>{e(ex['message'])}<div class='ev'>{e(ex['evidence'])}</div></td></tr>")
    h.append("</table></div>")
    cert = s["certification"]
    h.append(f"<p class='sub'>Certification math: proving a critical invariant holds below 1 per 100k calls at 95% confidence "
             f"needs {cert['calls_needed_for_1_per_100k_at_95']:,} violation-free calls (≈{cert['calls_needed_for_1_per_100k_at_95'] / 100000:.1f} days at 100k/day).</p>")
    h.append("</div></div></body></html>")
    return "".join(h)
