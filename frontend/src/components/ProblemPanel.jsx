import React, { useMemo } from "react";
import {
  caseTime,
  domainOf,
  fmtDate,
  fmtDateTime,
  fmtScore,
  shortEntity,
} from "../lib/model.js";
import { Empty, Eyebrow } from "./primitives.jsx";

const W = 1240;
const PAD_L = 92; // room for user labels
const PAD_R = 24;
const PAD_T = 30;
const PAD_B = 40;
const ROW_H = 26;
const MAX_ROWS = 26;
const DAY = 86400000;

function xTicks(min, max) {
  const span = Math.max(max - min, 3600000);
  const steps = [DAY, 2 * DAY, 3 * DAY, 7 * DAY, 14 * DAY, 28 * DAY];
  const step = steps.find((s) => span / s <= 7) || 90 * DAY;
  const first = new Date(min); first.setUTCHours(0, 0, 0, 0);
  const out = [];
  for (let t = first.getTime(); t <= max + step; t += step) if (t >= min) out.push(t);
  return out;
}

/**
 * OSINT swimlane: one row per user, every case a node on that user's line,
 * placed by time and sized by score. One panel = one problem statement,
 * standalone — no cross-domain correlation.
 */
function DomainGraph({ domain, cases, onSelect }) {
  const d = domainOf(domain);
  const model = useMemo(() => {
    const pts = cases.map((c) => ({ ...c, t: caseTime(c) })).filter((c) => c.t);
    if (!pts.length) return null;

    const scores = pts.map((p) => p.score);
    const sLo = Math.min(...scores);
    const sHi = Math.max(...scores);
    const rad = (s) => 3.4 + ((s - sLo) / (sHi - sLo || 1)) * 4.2;

    const tMin = Math.min(...pts.map((p) => p.t.getTime()));
    const tMax = Math.max(...pts.map((p) => p.t.getTime()));
    const pad = Math.max(tMax - tMin, 3600000) * 0.04;
    const tLo = tMin - pad, tHi = tMax + pad;
    const x = (t) => PAD_L + ((t - tLo) / (tHi - tLo)) * (W - PAD_L - PAD_R);

    const users = new Map();
    for (const p of pts) {
      if (!users.has(p.entity_id)) users.set(p.entity_id, []);
      users.get(p.entity_id).push(p);
    }
    let rows = [...users.entries()].map(([id, list]) => ({
      id,
      peak: Math.max(...list.map((p) => p.score)),
      nodes: list.sort((a, b) => a.t - b.t),
    }));
    rows.sort((a, b) => b.peak - a.peak);
    const hidden = Math.max(0, rows.length - MAX_ROWS);
    rows = rows.slice(0, MAX_ROWS);

    const H = PAD_T + rows.length * ROW_H + PAD_B;
    rows.forEach((r, i) => { r.y = PAD_T + i * ROW_H + ROW_H / 2; });
    return { rows, x, H, rad, xticks: xTicks(tLo, tHi), hidden };
  }, [cases]);

  if (!model) {
    return <div className="flex h-40 items-center justify-center text-[15px] text-chalk-faint">No timed cases in this domain.</div>;
  }
  const { rows, x, H, rad, xticks, hidden } = model;
  let lastLabelX = -Infinity;

  return (
    <div className="overflow-x-auto">
      <svg viewBox={`0 0 ${W} ${H}`} className="block w-full min-w-[760px]" role="img"
           aria-label={`${d.long} cases per user over time`}>
        <defs>
          <filter id={`glow-${domain}`} x="-120%" y="-120%" width="340%" height="340%">
            <feGaussianBlur stdDeviation="2.6" result="b" />
            <feMerge><feMergeNode in="b" /><feMergeNode in="SourceGraphic" /></feMerge>
          </filter>
        </defs>

        {xticks.map((t) => {
          const tx = x(t);
          if (tx < PAD_L - 1 || tx > W - PAD_R + 1) return null;
          const show = tx - lastLabelX > 78;
          if (show) lastLabelX = tx;
          return (
            <g key={t}>
              <line x1={tx} y1={PAD_T - 8} x2={tx} y2={H - PAD_B + 8} stroke="#10151C" strokeWidth="1" />
              {show && (
                <text x={tx} y={H - PAD_B + 26} textAnchor="middle" className="font-mono"
                      fontSize="11" fill="#4B5768" letterSpacing="0.1em">
                  {fmtDate(new Date(t)).toUpperCase()}
                </text>
              )}
            </g>
          );
        })}

        {rows.map((r, i) => (
          <g key={r.id} className="animate-fadeIn" style={{ animationDelay: `${Math.min(i, 26) * 18}ms` }}>
            <line x1={PAD_L} y1={r.y} x2={W - PAD_R} y2={r.y} stroke={d.hex} strokeWidth="1"
                  strokeOpacity="0.13" className="origin-left animate-growX"
                  style={{ animationDelay: `${Math.min(i, 26) * 18}ms` }} />
            <text x={PAD_L - 10} y={r.y + 4} textAnchor="end" className="font-mono" fontSize="11.5" fill="#7C8A9C">
              {shortEntity(r.id)}
            </text>
            {r.nodes.length > 1 && (
              <line x1={x(r.nodes[0].t.getTime())} y1={r.y} x2={x(r.nodes[r.nodes.length - 1].t.getTime())} y2={r.y}
                    stroke={d.hex} strokeWidth="1.5" strokeOpacity="0.4" className="origin-left animate-growX"
                    style={{ animationDelay: `${Math.min(i, 26) * 18}ms` }} />
            )}
            {r.nodes.map((n) => (
              <circle key={n.case_id} cx={x(n.t.getTime())} cy={r.y} r={rad(n.score)}
                      fill={d.hex} stroke="#0B0F14" strokeWidth="1.25"
                      className="cursor-pointer transition-all"
                      style={{ opacity: 0.55 + 0.45 * n.score }}
                      filter={`url(#glow-${domain})`}
                      onClick={() => onSelect?.(n.case_id)}>
                <title>{`${shortEntity(n.entity_id)} · ${fmtScore(n.score)} · ${fmtDateTime(n.t)}`}</title>
              </circle>
            ))}
          </g>
        ))}

        {hidden > 0 && (
          <text x={PAD_L} y={H - 6} className="font-mono" fontSize="11" fill="#4B5768">
            +{hidden} more users below threshold view
          </text>
        )}
      </svg>
    </div>
  );
}

/** Score histogram — the detector's own character. */
function MiniDist({ values, hex }) {
  const bins = useMemo(() => {
    const b = new Array(20).fill(0);
    values.forEach((v) => b[Math.min(19, Math.floor(v * 20))]++);
    return b;
  }, [values]);
  const max = Math.max(1, ...bins);
  return (
    <div className="flex h-16 items-end gap-[2px]">
      {bins.map((n, i) => (
        <div key={i} className="flex-1 origin-bottom animate-growY rounded-[1px]"
             title={`${(i / 20).toFixed(2)}–${((i + 1) / 20).toFixed(2)}: ${n}`}
             style={{ height: `${(n / max) * 100}%`, minHeight: n ? "3px" : "1px",
                      background: n ? hex : "#1A222C", opacity: n ? 0.4 + 0.6 * (n / max) : 1,
                      animationDelay: `${i * 20}ms` }} />
      ))}
    </div>
  );
}

function Stat({ label, value, hex }) {
  return (
    <div>
      <Eyebrow>{label}</Eyebrow>
      <div className="tnum mt-1 font-mono text-[26px] leading-none" style={{ color: hex || "#E7ECF3" }}>{value}</div>
    </div>
  );
}

/**
 * One problem statement, on its own. No cross-domain correlation — just this
 * detector's population of users and cases.
 */
export default function ProblemPanel({ domain, cases, onSelect, title, sub }) {
  const d = domainOf(domain);
  const scores = cases.map((c) => c.score);
  const users = new Set(cases.map((c) => c.entity_id)).size;
  const mean = scores.length ? scores.reduce((a, b) => a + b, 0) / scores.length : 0;
  const peak = scores.length ? Math.max(...scores) : 0;

  const top = useMemo(
    () => [...cases].sort((a, b) => b.score - a.score).slice(0, 8),
    [cases]
  );

  return (
    <section className="panel p-5">
      {/* heading */}
      <div className="flex flex-wrap items-end justify-between gap-4 border-b rule pb-4"
           style={{ borderColor: `${d.hex}30` }}>
        <div className="flex items-center gap-3">
          <span className="h-8 w-1.5 rounded-full" style={{ background: d.hex }} />
          <div>
            <div className="flex items-center gap-2.5">
              <span className="font-mono text-[15px] font-bold tracking-[0.14em]" style={{ color: d.hex }}>{d.tag}</span>
              <h2 className="text-[20px] font-semibold tracking-tight text-chalk">{title}</h2>
            </div>
            <p className="mt-0.5 text-[13.5px] text-chalk-faint">{sub}</p>
          </div>
        </div>
        <div className="flex gap-7">
          <Stat label="Cases" value={cases.length} hex={d.hex} />
          <Stat label="Users" value={users} />
          <Stat label="Peak" value={fmtScore(peak)} hex={d.hex} />
          <Stat label="Mean" value={fmtScore(mean)} />
        </div>
      </div>

      {cases.length === 0 ? (
        <Empty>No {d.label.toLowerCase()} cases yet.</Empty>
      ) : (
        <>
          {/* the OSINT graph */}
          <div className="mt-4">
            <div className="flex items-center justify-between">
              <Eyebrow>Cases over time · each row = one user · node = a case</Eyebrow>
              <span className="hidden font-mono text-micro text-chalk-faint sm:inline">click a node to open the case</span>
            </div>
            <div className="mt-2">
              <DomainGraph domain={domain} cases={cases} onSelect={onSelect} />
            </div>
          </div>

          {/* distribution + top offenders */}
          <div className="mt-5 grid gap-6 lg:grid-cols-[300px_1fr]">
            <div>
              <Eyebrow>Score distribution</Eyebrow>
              <div className="mt-3 panel bg-ink-900/50 p-4"><MiniDist values={scores} hex={d.hex} /></div>
              <div className="mt-1.5 flex justify-between font-mono text-micro text-chalk-faint">
                <span>0·00</span><span>0·50</span><span>1·00</span>
              </div>
            </div>
            <div>
              <Eyebrow>Highest-risk users</Eyebrow>
              <div className="mt-3 overflow-x-auto">
                <table className="w-full min-w-[520px] border-collapse text-left">
                  <thead>
                    <tr className="border-b rule">
                      {["User", "Score", "Top driver", "Detected", "Decision"].map((h, i) => (
                        <th key={h} className={`pb-2 eyebrow font-semibold ${i === 1 ? "pr-6 text-right" : "pr-3"}`}>{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {top.map((c) => (
                      <tr key={c.case_id} onClick={() => onSelect?.(c.case_id)}
                          className="cursor-pointer border-b border-ink-800/70 transition-colors hover:bg-ink-850">
                        <td className="py-2 pr-3 font-mono text-[14.5px] text-chalk">{shortEntity(c.entity_id)}</td>
                        <td className="tnum py-2 pr-6 text-right font-mono text-[14.5px]" style={{ color: d.hex }}>{fmtScore(c.score)}</td>
                        <td className="max-w-[260px] truncate py-2 pr-3 font-mono text-[13px] text-chalk-dim" title={c.assessment?.reasons?.[0]?.raw_value}>
                          {c.assessment?.reasons?.[0]?.signal_name || "—"}
                        </td>
                        <td className="py-2 pr-3 font-mono text-micro text-chalk-faint">{fmtDateTime(caseTime(c))}</td>
                        <td className="py-2 font-mono text-micro uppercase tracking-wider text-chalk-faint">{c.access_decision}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
