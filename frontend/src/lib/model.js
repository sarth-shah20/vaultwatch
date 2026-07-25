// Domain + decision vocabulary, and the derived shapes the UI needs.
// PS1 and PS2 are independent problem statements — there is no cross-domain
// correlation. Every Case wraps exactly one scored RiskAssessment from one
// domain, with a decision derived from that domain's own score alone.

export const DOMAIN = {
  ps1_behavioral: {
    key: "ps1_behavioral",
    tag: "EMP",
    label: "Employee",
    long: "Employee insider-risk monitoring",
    hex: "#6E4BFF",
    text: "text-ps1",
    bg: "bg-ps1",
    ring: "ring-ps1/40",
    ghost: "bg-ps1-ghost",
    border: "border-ps1/30",
  },
  ps2_transaction: {
    key: "ps2_transaction",
    tag: "CUS",
    label: "Customer",
    long: "Customer transaction-fraud monitoring",
    hex: "#FF5A36",
    text: "text-ps2",
    bg: "bg-ps2",
    ring: "ring-ps2/40",
    ghost: "bg-ps2-ghost",
    border: "border-ps2/30",
  },
};

export const domainOf = (key) =>
  DOMAIN[key] || { key, tag: "—", label: key, long: key, hex: "#5D6B7D", text: "text-chalk-faint", bg: "bg-ink-600", ghost: "bg-ink-800", border: "border-ink-600" };

// Mirrors backend decide_access() exactly — a single domain's own score, alone.
export const DECISION = {
  revoke: {
    key: "revoke",
    label: "Revoke access",
    short: "REVOKE",
    rank: 3,
    rule: "score ≥ 0.90",
    hex: "#E5484D",
    text: "text-alert",
    bg: "bg-alert",
    chip: "bg-alert/12 text-alert-soft border-alert/30",
  },
  step_up_auth: {
    key: "step_up_auth",
    label: "Step-up authentication",
    short: "STEP-UP",
    rank: 2,
    rule: "score ≥ 0.70",
    hex: "#E8A33D",
    text: "text-ps1",
    bg: "bg-ps1",
    chip: "bg-ps1/12 text-ps1-soft border-ps1/30",
  },
  throttle: {
    key: "throttle",
    label: "Throttle activity",
    short: "THROTTLE",
    rank: 1,
    rule: "score ≥ 0.40",
    hex: "#7ADCF3",
    text: "text-ps2-soft",
    bg: "bg-ps2",
    chip: "bg-ps2/12 text-ps2-soft border-ps2/30",
  },
  allow: {
    key: "allow",
    label: "Allow",
    short: "ALLOW",
    rank: 0,
    rule: "below all thresholds",
    hex: "#3DD68C",
    text: "text-good",
    bg: "bg-good",
    chip: "bg-good/12 text-good border-good/30",
  },
};

export const decisionOf = (key) => DECISION[key] || DECISION.allow;

// ---- derived helpers -------------------------------------------------------

export const parseTime = (iso) => (iso ? new Date(iso) : null);

/** The moment a case's evidence happened — null if the assessment carries no event_time. */
export const caseTime = (c) => parseTime(c?.assessment?.event_time);

/** Shorten an entity id for dense display: "CERT:CET3786" -> "CET3786". */
export const shortEntity = (id) => (id || "").replace(/^CERT:/, "");

// ---- formatting ------------------------------------------------------------

const UTC = { timeZone: "UTC" };

export const fmtScore = (n) => (n == null ? "—" : n.toFixed(3).replace(/^0/, "·"));
export const fmtPct = (n) => (n == null ? "—" : `${Math.round(n * 100)}%`);

export const riskBand = (score = 0) => {
  if (score >= 0.9) return { label: "Critical", color: "#D43D2F" };
  if (score >= 0.7) return { label: "High", color: "#D96C20" };
  if (score >= 0.4) return { label: "Elevated", color: "#6E4BFF" };
  return { label: "Low", color: "#16885A" };
};

export const fmtDate = (d) =>
  d ? d.toLocaleDateString("en-GB", { ...UTC, day: "2-digit", month: "short" }) : "—";

export const fmtClock = (d) =>
  d ? d.toLocaleTimeString("en-GB", { ...UTC, hour: "2-digit", minute: "2-digit" }) : "—";

export const fmtDateTime = (d) => (d ? `${fmtDate(d)} ${fmtClock(d)}Z` : "—");
