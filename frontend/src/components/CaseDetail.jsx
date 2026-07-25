import React, { useState } from "react";
import {
  decisionOf,
  domainOf,
  fmtDateTime,
  fmtScore,
  parseTime,
  shortEntity,
} from "../lib/model.js";
import { sendFeedback } from "../lib/api.js";
import { DecisionChip, DomainTag, Eyebrow } from "./primitives.jsx";

/** Shows the actual gate: this domain's own score alone drives the decision. */
function DecisionLadder({ score, active }) {
  const rungs = [
    { k: "revoke", ok: score >= 0.9, note: "score ≥ ·900" },
    { k: "step_up_auth", ok: score >= 0.7, note: "score ≥ ·700" },
    { k: "throttle", ok: score >= 0.4, note: "score ≥ ·400" },
    { k: "allow", ok: true, note: "below thresholds" },
  ];

  return (
    <div>
      <Eyebrow>Decision gate</Eyebrow>
      <div className="mt-2.5 space-y-1">
        {rungs.map((r) => {
          const d = decisionOf(r.k);
          const on = r.k === active;
          return (
            <div key={r.k}
                 className={`flex items-center gap-3 rounded-sm border px-2.5 py-1.5 transition-colors ${
                   on ? "border-transparent" : "border-transparent opacity-45"}`}
                 style={on ? { background: `${d.hex}14`, borderColor: `${d.hex}40` } : undefined}>
              <span className="h-1.5 w-1.5 rounded-full" style={{ background: on ? d.hex : "#2A3644" }} />
              <span className="font-mono text-tiny uppercase tracking-[0.1em]" style={{ color: on ? d.hex : "#5D6B7D" }}>
                {d.short}
              </span>
              <span className="ml-auto font-mono text-micro text-chalk-faint">{r.note}</span>
            </div>
          );
        })}
      </div>
      <p className="mt-3 text-[13.5px] leading-relaxed text-chalk-faint">
        PS1 and PS2 are independent detectors — this decision comes from this domain's own score alone.
      </p>
    </div>
  );
}

const ACTIONS = [
  { key: "acknowledge", label: "Acknowledge" },
  { key: "escalate", label: "Escalate" },
  { key: "dismiss", label: "Dismiss" },
];

export default function CaseDetail({ case: c, onUpdated, onClose }) {
  const [busy, setBusy] = useState(null);
  const [err, setErr] = useState(null);
  const d = decisionOf(c.access_decision);
  const dom = domainOf(c.domain);
  const assessment = c.assessment || {};

  async function act(action) {
    setBusy(action);
    setErr(null);
    try {
      onUpdated(await sendFeedback(c.case_id, action));
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="animate-riseIn">
      {/* header */}
      <div className="flex flex-wrap items-start justify-between gap-4 border-b rule pb-4">
        <div className="min-w-0">
          <div className="flex items-center gap-2.5">
            <DomainTag domain={c.domain} />
            <h3 className="font-mono text-[21px] font-semibold tracking-tight text-chalk">
              {shortEntity(c.entity_id)}
            </h3>
            <DecisionChip decision={c.access_decision} size="lg" />
            {c.suppressed && (
              <span className="rounded-sm border border-ink-600 px-2 py-0.5 font-mono text-micro uppercase tracking-wider text-chalk-faint">
                suppressed
              </span>
            )}
          </div>
          <p className="mt-1.5 font-mono text-micro text-chalk-faint">{c.case_id}</p>
        </div>

        <div className="flex items-center gap-6">
          <div className="text-right">
            <Eyebrow>Score</Eyebrow>
            <div className="tnum mt-0.5 font-mono text-[28px] leading-none" style={{ color: d.hex }}>
              {fmtScore(c.score)}
            </div>
          </div>
          <div className="text-right">
            <Eyebrow>Status</Eyebrow>
            <div className="mt-1 font-mono text-tiny uppercase tracking-wider text-chalk">{c.status}</div>
          </div>
          {onClose && (
            <button onClick={onClose} className="focusable rounded border border-ink-700 px-2 py-1 text-tiny text-chalk-dim hover:border-ink-500 hover:text-chalk">
              Close
            </button>
          )}
        </div>
      </div>

      {/* evidence */}
      <div className="mt-5 rounded border p-4" style={{ borderColor: `${dom.hex}2e`, background: `${dom.hex}09` }}>
        <div className="space-y-2.5">
          {(assessment.reasons || []).map((r, i) => (
            <div key={i}>
              <div className="flex items-baseline justify-between gap-3">
                <span className="font-mono text-[13.5px] text-chalk">{r.signal_name}</span>
                <span className="tnum font-mono text-micro text-chalk-faint">{(r.weight * 100).toFixed(0)}%</span>
              </div>
              <div className="mt-1 h-[2px] w-full overflow-hidden bg-ink-700">
                <div className="h-full" style={{ width: `${Math.max(2, r.weight * 100)}%`, background: dom.hex }} />
              </div>
              <p className="mt-1 text-[13.5px] leading-snug text-chalk-dim">{r.raw_value}</p>
            </div>
          ))}
        </div>

        <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-1.5 border-t rule pt-3 font-mono text-micro sm:grid-cols-4">
          <dt className="text-chalk-faint">EVENT</dt>
          <dd className="text-right text-chalk-dim sm:text-left">{fmtDateTime(parseTime(assessment.event_time))}</dd>
          <dt className="text-chalk-faint">SOURCE</dt>
          <dd className="truncate text-right text-chalk-dim sm:text-left" title={assessment.source}>{assessment.source}</dd>
          <dt className="text-chalk-faint">MODEL</dt>
          <dd className="truncate text-right text-chalk-dim sm:text-left" title={assessment.model_version}>{assessment.model_version}</dd>
          <dt className="text-chalk-faint">BASIS</dt>
          <dd className="truncate text-right text-chalk-dim sm:text-left" title={assessment.time_basis}>{assessment.time_basis}</dd>
        </dl>
      </div>

      {/* gate + analyst actions */}
      <div className="mt-6 grid gap-6 lg:grid-cols-[1fr_260px]">
        <DecisionLadder score={c.score} active={c.access_decision} />
        <div>
          <Eyebrow>Analyst</Eyebrow>
          <div className="mt-2.5 flex flex-col gap-1.5">
            {ACTIONS.map((a) => (
              <button key={a.key} disabled={!!busy} onClick={() => act(a.key)}
                      className="focusable flex items-center justify-between rounded-sm border border-ink-700 px-3 py-2 text-left text-[14.5px] text-chalk-dim transition-colors hover:border-ink-500 hover:bg-ink-800 hover:text-chalk disabled:opacity-40">
                <span>{a.label}</span>
                <span className="font-mono text-micro text-chalk-faint">{busy === a.key ? "···" : "→"}</span>
              </button>
            ))}
          </div>
          {err && <p className="mt-2 font-mono text-micro text-alert-soft">{err}</p>}
          <p className="mt-3 text-[13.5px] leading-relaxed text-chalk-faint">
            Dismissing suppresses future lone alerts for this entity.
          </p>
        </div>
      </div>
    </div>
  );
}
