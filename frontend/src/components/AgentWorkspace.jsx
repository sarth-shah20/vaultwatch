import React, { useEffect, useMemo, useRef, useState } from "react";
import { chatWithAgent, sendFeedback } from "../lib/api.js";
import { activityRows, displayIdentity } from "../lib/activity.js";
import { decisionOf, fmtDateTime, parseTime } from "../lib/model.js";

const QUICK_QUESTIONS = ["Why is this risky?", "What should I verify?"];

const STATUS_ACTIONS = {
  new: [
    { key: "acknowledge", label: "Acknowledge" },
    { key: "escalate", label: "Escalate" },
    { key: "dismiss", label: "Dismiss" },
  ],
  escalated: [
    { key: "acknowledge", label: "Acknowledge" },
    { key: "dismiss", label: "Dismiss" },
  ],
  acknowledged: [
    { key: "escalate", label: "Escalate" },
    { key: "dismiss", label: "Dismiss" },
  ],
  dismissed: [],
};

function CaseChat({ caseId, agentConfigured, accent }) {
  const [turns, setTurns] = useState([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const bottomRef = useRef(null);

  useEffect(() => {
    setTurns([]);
    setInput("");
    setError("");
  }, [caseId]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [turns, busy]);

  async function send(text) {
    const message = text.trim();
    if (!message || busy) return;
    const history = turns.map(({ role, content }) => ({ role, content }));
    setTurns((current) => [...current, { role: "user", content: message }]);
    setInput("");
    setError("");
    setBusy(true);
    try {
      const result = await chatWithAgent(caseId, message, history);
      setTurns((current) => [
        ...current,
        { role: "assistant", content: result.reply, tools: result.tools_used || [] },
      ]);
    } catch (err) {
      setError(err.message || "The agent could not answer.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="chat-pane">
      <div className="section-title">
        <h3>Ask the agent</h3>
        <span className={agentConfigured ? "ready" : ""}>
          {agentConfigured ? "Ready" : "Model pending"}
        </span>
      </div>

      <div className="chat-body">
        {!turns.length && (
          <div className="chat-empty">
            <p>Ask for evidence or the next investigative step.</p>
            <div>
              {QUICK_QUESTIONS.map((question) => (
                <button key={question} onClick={() => send(question)}>{question}</button>
              ))}
            </div>
          </div>
        )}

        {turns.map((turn, index) => (
          <div key={index} className={`message ${turn.role}`}>
            <p>{turn.content}</p>
            {!!turn.tools?.length && <small>Checked {turn.tools.join(", ")}</small>}
          </div>
        ))}
        {busy && <div className="message assistant typing">Thinking…</div>}
        <div ref={bottomRef} />
      </div>

      <form
        className="chat-form"
        onSubmit={(event) => {
          event.preventDefault();
          send(input);
        }}
      >
        {error && <div className="chat-error">{error}</div>}
        <div>
          <input
            value={input}
            onChange={(event) => setInput(event.target.value)}
            placeholder={agentConfigured ? "Ask about this case…" : "Connect Gemma or Gemini to chat"}
            maxLength={4000}
          />
          <button
            type="submit"
            disabled={!input.trim() || busy}
            style={{ background: accent }}
            aria-label="Send message"
          >
            ↑
          </button>
        </div>
      </form>
    </section>
  );
}

function ActivityLog({ caseData }) {
  const rows = activityRows(caseData);
  return (
    <section className="activity-log">
      <div className="section-title">
        <h3>Activity log</h3>
        <span>{rows.length} {rows.length === 1 ? "entry" : "entries"}</span>
      </div>
      <div>
        {rows.map((row, index) => (
          <div className="log-row" key={`${row.label}-${index}`}>
            <span className="log-dot" />
            <div>
              <strong>{row.label}</strong>
              <p>{row.value}</p>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

function MoreDetails({ assessment }) {
  const context = Object.entries(assessment?.event_context || {}).filter(([, value]) => {
    if (value == null || value === "") return false;
    return !Array.isArray(value) || value.length > 0;
  });
  if (!context.length) return null;

  return (
    <details className="case-details">
      <summary>Event details</summary>
      <dl>
        {context.map(([key, value]) => (
          <div key={key}>
            <dt>{key.replaceAll("_", " ")}</dt>
            <dd title={String(value)}>{Array.isArray(value) ? value.join(", ") : String(value)}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

export default function AgentWorkspace({ caseData: c, onUpdated, agentConfigured, accent }) {
  const [busyAction, setBusyAction] = useState("");
  const [actionError, setActionError] = useState("");
  const assessment = c?.assessment || {};
  const analysis = assessment.agent_analysis;
  const enforced = decisionOf(c?.access_decision);
  const actions = STATUS_ACTIONS[c?.status] || [];

  const title = useMemo(() => {
    return displayIdentity(c);
  }, [c]);

  async function applyAction(key) {
    setBusyAction(key);
    setActionError("");
    try {
      onUpdated?.(await sendFeedback(c.case_id, key));
    } catch (error) {
      setActionError(error.message || "Action failed.");
    } finally {
      setBusyAction("");
    }
  }

  if (!c) return <div className="empty-workspace">Select an alert.</div>;

  const complete = analysis?.status === "completed";
  const evidence = (analysis?.evidence || []).slice(0, 3);

  return (
    <article className="workspace">
      <header className="case-header">
        <div>
          <div className="case-kicker">
            <span>{c.status}</span>
            <span>{fmtDateTime(parseTime(assessment.event_time))}</span>
          </div>
          <h2>{title}</h2>
          <p>{assessment.source || c.case_id}</p>
        </div>

        <div className="case-score">
          <strong>{Math.round(c.score * 100)}</strong>
          <span style={{ color: enforced.hex }}>{enforced.label}</span>
        </div>
      </header>

      <div className="case-actions">
        {actions.map((item) => (
          <button
            key={item.key}
            disabled={!!busyAction}
            className={item.key === "escalate" ? "primary-action" : ""}
            style={item.key === "escalate" ? { background: accent } : undefined}
            onClick={() => applyAction(item.key)}
          >
            {busyAction === item.key ? "Working…" : item.label}
          </button>
        ))}
        {!actions.length && <span>Workflow complete</span>}
        {actionError && <em>{actionError}</em>}
      </div>

      <div className="workspace-grid">
        <div className="brief-pane">
          <section className="agent-brief">
            <div className="section-title">
              <h3>Agent brief</h3>
              {complete && (
                <span className="ready">Analysis ready</span>
              )}
            </div>

            {complete ? (
              <>
                <p className="brief-summary">{analysis.summary}</p>
                {!!evidence.length && (
                  <ul>
                    {evidence.map((item, index) => (
                      <li key={`${item.source}-${index}`}>
                        <span style={{ background: accent }} />
                        <p>{item.finding}</p>
                      </li>
                    ))}
                  </ul>
                )}
              </>
            ) : (
              <p className="brief-pending">
                {analysis?.error || "Agent analysis will appear when the shared model is connected."}
              </p>
            )}

            <CaseChat caseId={c.case_id} agentConfigured={agentConfigured} accent={accent} />
          </section>
        </div>

        <aside className="log-pane">
          <ActivityLog caseData={c} />
          <MoreDetails assessment={assessment} />
        </aside>
      </div>
    </article>
  );
}
