import React, { useCallback, useEffect, useMemo, useState } from "react";
import AgentWorkspace from "./components/AgentWorkspace.jsx";
import { getCases, getHealth } from "./lib/api.js";
import { displayIdentity, primaryActivity } from "./lib/activity.js";
import { caseTime, fmtDateTime } from "./lib/model.js";

const SECTIONS = [
  { id: "employees", domain: "ps1_behavioral", label: "Employees", accent: "#6E4BFF" },
  { id: "customers", domain: "ps2_transaction", label: "Customers", accent: "#FF5A36" },
];

function AlertQueue({ section, cases, selectedId, onSelect, loading }) {
  const [query, setQuery] = useState("");

  useEffect(() => setQuery(""), [section.id]);

  const visible = useMemo(() => {
    const term = query.trim().toLowerCase();
    return [...cases]
      .filter((item) => {
        if (!term) return true;
        const reason = item.assessment?.reasons?.[0] || {};
        return [displayIdentity(item), reason.signal_name, primaryActivity(item)]
          .some((value) => String(value || "").toLowerCase().includes(term));
      })
      .sort((a, b) => b.score - a.score);
  }, [cases, query, section]);

  return (
    <aside className="queue">
      <div className="queue-head">
        <div className="queue-title">
          <h1>{cases.length} alerts</h1>
          <span>Highest risk first</span>
        </div>
        <label className="search">
          <span aria-hidden="true">⌕</span>
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={`Search ${section.label.toLowerCase()}`}
            aria-label={`Search ${section.label.toLowerCase()} alerts`}
          />
        </label>
      </div>

      <div className="queue-list">
        {loading && Array.from({ length: 7 }).map((_, index) => (
          <div className="alert-skeleton" key={index} />
        ))}

        {!loading && !visible.length && (
          <div className="empty-state">No matching alerts.</div>
        )}

        {!loading && visible.map((item) => {
          const selected = item.case_id === selectedId;
          const score = Math.round(item.score * 100);
          return (
            <button
              key={item.case_id}
              className={`alert-item ${selected ? "is-selected" : ""}`}
              style={{ "--accent": section.accent }}
              onClick={() => onSelect(item.case_id)}
            >
              <div className="risk-number">{score}</div>
              <div className="alert-copy">
                <div className="alert-line">
                  <strong>{displayIdentity(item)}</strong>
                  <time>{fmtDateTime(caseTime(item))}</time>
                </div>
                <p>{primaryActivity(item)}</p>
              </div>
            </button>
          );
        })}
      </div>
    </aside>
  );
}

export default function App() {
  const [activeId, setActiveId] = useState(() => {
    const section = new URLSearchParams(window.location.search).get("section");
    return SECTIONS.some((item) => item.id === section) ? section : "employees";
  });
  const [data, setData] = useState({
    phase: "loading",
    health: null,
    ps1_behavioral: [],
    ps2_transaction: [],
    error: null,
  });
  const [selectedByDomain, setSelectedByDomain] = useState({
    ps1_behavioral: null,
    ps2_transaction: null,
  });

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setData((current) => ({ ...current, phase: "loading" }));
    try {
      const [health, employeeCases, customerCases] = await Promise.all([
        getHealth(),
        getCases("ps1_behavioral"),
        getCases("ps2_transaction"),
      ]);
      setData({
        phase: "ready",
        health,
        ps1_behavioral: employeeCases.cases || [],
        ps2_transaction: customerCases.cases || [],
        error: null,
      });
    } catch (error) {
      setData((current) => ({ ...current, phase: "error", error }));
    }
  }, []);

  useEffect(() => {
    load();
    const timer = window.setInterval(() => load(true), 30000);
    return () => window.clearInterval(timer);
  }, [load]);

  const section = SECTIONS.find((item) => item.id === activeId) || SECTIONS[0];
  const cases = data[section.domain] || [];
  const sortedCases = useMemo(() => [...cases].sort((a, b) => b.score - a.score), [cases]);
  const selectedId = selectedByDomain[section.domain];
  const selected = sortedCases.find((item) => item.case_id === selectedId) || sortedCases[0] || null;

  useEffect(() => {
    if (selected && selected.case_id !== selectedId) {
      setSelectedByDomain((current) => ({ ...current, [section.domain]: selected.case_id }));
    }
  }, [section.domain, selected, selectedId]);

  useEffect(() => {
    const url = new URL(window.location.href);
    if (activeId === "employees") url.searchParams.delete("section");
    else url.searchParams.set("section", activeId);
    window.history.replaceState({}, "", url);
  }, [activeId]);

  function updateCase(updated) {
    setData((current) => ({
      ...current,
      [updated.domain]: current[updated.domain].map((item) =>
        item.case_id === updated.case_id ? { ...item, ...updated } : item
      ),
    }));
  }

  return (
    <div className="app-shell" style={{ "--accent": section.accent }}>
      <header className="topbar">
        <button className="brand" onClick={() => load(true)} title="Refresh alerts">
          <span className="brand-mark">V</span>
          <span>VaultWatch</span>
        </button>

        <nav className="tabs" aria-label="Monitoring sections">
          {SECTIONS.map((item) => (
            <button
              key={item.id}
              className={item.id === activeId ? "active" : ""}
              style={item.id === activeId ? { "--tab-accent": item.accent } : undefined}
              onClick={() => setActiveId(item.id)}
            >
              {item.label}
              <span>{data[item.domain]?.length || 0}</span>
            </button>
          ))}
        </nav>

        <div className="live-status" title={data.health?.agent?.model || "Shared model not selected"}>
          <span className={data.health?.status === "ok" ? "online" : ""} />
          {data.health?.status === "ok" ? "Live" : "Offline"}
        </div>
      </header>

      {data.phase === "error" ? (
        <main className="error-page">
          <h1>API unavailable</h1>
          <p>{String(data.error?.message || "Start the backend and try again.")}</p>
          <button onClick={() => load()}>Retry</button>
        </main>
      ) : (
        <main className="main-layout">
          <AlertQueue
            section={section}
            cases={sortedCases}
            selectedId={selected?.case_id}
            onSelect={(caseId) =>
              setSelectedByDomain((current) => ({ ...current, [section.domain]: caseId }))
            }
            loading={data.phase === "loading"}
          />
          <AgentWorkspace
            key={selected?.case_id || section.domain}
            caseData={selected}
            onUpdated={updateCase}
            agentConfigured={!!data.health?.agent?.configured}
            accent={section.accent}
          />
        </main>
      )}
    </div>
  );
}
