import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getCases, getHealth, getProviders } from "./lib/api.js";
import CaseDetail from "./components/CaseDetail.jsx";
import InjectPanel from "./components/InjectPanel.jsx";
import ProblemPanel from "./components/ProblemPanel.jsx";
import QuantumView from "./components/QuantumView.jsx";
import { ErrorNote, Skeleton } from "./components/primitives.jsx";

const VIEWS = [
  { id: "cases", label: "Cases" },
  { id: "quantum", label: "Quantum" },
];

function Mark({ onClick }) {
  return (
    <button
      onClick={onClick}
      title="Back to home"
      className="focusable flex items-center gap-3 rounded-sm transition-opacity hover:opacity-80"
    >
      {/* Two independent lanes — PS1 and PS2, side by side, never merging. */}
      <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden className="shrink-0">
        <path d="M3 8 L23 8" stroke="#E8A33D" strokeWidth="1.75" strokeLinecap="round" />
        <path d="M3 18 L23 18" stroke="#3DC5E8" strokeWidth="1.75" strokeLinecap="round" />
      </svg>
      <div className="text-left leading-none">
        <div className="text-[17px] font-semibold tracking-tight text-chalk">VaultWatch</div>
        <div className="mt-1 text-micro uppercase tracking-[0.18em] text-chalk-faint">
          Insider-threat + fraud detection
        </div>
      </div>
    </button>
  );
}

function Health({ health, providers }) {
  const ok = health?.status === "ok";
  return (
    <div className="flex items-center gap-4">
      {providers && (
        <span className="hidden font-mono text-micro uppercase tracking-wider text-chalk-faint lg:inline">
          ps1: {providers.primary}
          <span className="text-ink-500"> · shadow </span>
          {providers.shadow}
        </span>
      )}
      <span className="inline-flex items-center gap-2 rounded-sm border border-ink-700 bg-ink-850 px-2.5 py-1">
        <span className={`h-1.5 w-1.5 rounded-full ${ok ? "animate-breathe bg-good" : "bg-alert"}`} />
        <span className="font-mono text-micro uppercase tracking-wider text-chalk-dim">
          {ok ? `live · ${health.cases} cases` : "api down"}
        </span>
      </span>
    </div>
  );
}

export default function App() {
  const [state, setState] = useState({ phase: "loading", ps1: [], ps2: [], health: null, providers: null });
  const [view, setView] = useState(() => {
    const v = new URLSearchParams(window.location.search).get("view");
    return VIEWS.some((x) => x.id === v) ? v : "cases";
  });
  const [selectedId, setSelectedId] = useState(
    () => new URLSearchParams(window.location.search).get("case") || null
  );
  const [showInject, setShowInject] = useState(
    () => new URLSearchParams(window.location.search).get("inject") === "1"
  );
  const [recentIds, setRecentIds] = useState(new Set());
  const detailRef = useRef(null);

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setState((s) => ({ ...s, phase: "loading" }));
    try {
      const [health, ps1Listing, ps2Listing, providers] = await Promise.all([
        getHealth(),
        getCases("ps1_behavioral"),
        getCases("ps2_transaction"),
        getProviders().catch(() => null),
      ]);
      setState({ phase: "ready", ps1: ps1Listing.cases || [], ps2: ps2Listing.cases || [], health, providers });
    } catch (error) {
      setState({ phase: "error", ps1: [], ps2: [], health: null, providers: null, error });
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    const url = new URL(window.location.href);
    if (selectedId) url.searchParams.set("case", selectedId);
    else url.searchParams.delete("case");
    if (view !== "cases") url.searchParams.set("view", view);
    else url.searchParams.delete("view");
    window.history.replaceState({}, "", url);
  }, [selectedId, view]);

  const selected = useMemo(
    () => [...state.ps1, ...state.ps2].find((c) => c.case_id === selectedId) || null,
    [state.ps1, state.ps2, selectedId]
  );

  const goHome = useCallback(() => {
    setSelectedId(null);
    setView("cases");
    setShowInject(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }, []);

  const applyUpdate = (updated) =>
    setState((s) => ({
      ...s,
      ps1: s.ps1.map((c) => (c.case_id === updated.case_id ? { ...c, ...updated } : c)),
      ps2: s.ps2.map((c) => (c.case_id === updated.case_id ? { ...c, ...updated } : c)),
    }));

  const selectAndScroll = useCallback((id) => {
    setSelectedId(id);
    if (id) setTimeout(() => detailRef.current?.scrollIntoView({ behavior: "smooth", block: "center" }), 80);
  }, []);

  // After a live injection, reload and flag whatever changed so it visibly lands.
  const handleIngested = useCallback(async (affected) => {
    await load(true);
    if (affected?.length) {
      setRecentIds(new Set(affected));
      setSelectedId(affected[0]);
      setView("cases");
      setTimeout(() => detailRef.current?.scrollIntoView({ behavior: "smooth", block: "center" }), 120);
      setTimeout(() => setRecentIds(new Set()), 6000);
    }
  }, [load]);

  return (
    <div className="mx-auto flex min-h-screen max-w-[1400px] flex-col px-6 pb-20 lg:px-10">
      {/* header */}
      <header className="sticky top-0 z-20 -mx-6 mb-8 border-b rule bg-ink-900/85 px-6 py-4 backdrop-blur lg:-mx-10 lg:px-10">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <Mark onClick={goHome} />
          <div className="flex items-center gap-4">
            <Health health={state.health} providers={state.providers} />
            <button
              onClick={() => setShowInject((v) => !v)}
              className="focusable rounded-sm border border-alert/40 bg-alert/10 px-3 py-1.5 font-mono text-micro uppercase tracking-[0.12em] text-alert-soft transition-colors hover:bg-alert/20"
            >
              {showInject ? "Hide inject" : "Inject signal"}
            </button>
          </div>
        </div>

        <nav className="mt-4 flex gap-1 border-t rule pt-3">
          {VIEWS.map((v) => (
            <button
              key={v.id}
              onClick={() => setView(v.id)}
              className={`focusable rounded-sm px-3 py-1.5 text-[14.5px] transition-colors ${
                view === v.id ? "bg-ink-800 text-chalk" : "text-chalk-faint hover:bg-ink-850 hover:text-chalk-dim"
              }`}
            >
              {v.label}
            </button>
          ))}
        </nav>
      </header>

      {state.phase === "error" && <ErrorNote error={state.error} onRetry={() => load()} />}

      {state.phase === "loading" && (
        <div className="space-y-4">
          <Skeleton className="h-28" />
          <Skeleton className="h-72" />
          <Skeleton className="h-52" />
        </div>
      )}

      {state.phase === "ready" && (
        <main className="flex flex-col gap-8">
          {showInject && (
            <InjectPanel onIngested={handleIngested} onClose={() => setShowInject(false)} />
          )}

          {view === "cases" && (
            <>
              <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                <h1 className="text-[26px] font-semibold leading-tight tracking-tight text-chalk sm:text-[30px]">
                  Two problem statements. Two engines.
                </h1>
                <span className="text-[15px] text-chalk-faint">Insider behaviour and transaction fraud, each scored live — no cross-domain correlation.</span>
              </div>

              {selected && (
                <section ref={detailRef}>
                  <button
                    onClick={() => setSelectedId(null)}
                    className="focusable mb-2 inline-flex items-center gap-1.5 text-[13.5px] text-chalk-faint transition-colors hover:text-chalk"
                  >
                    <span aria-hidden>←</span> Close case
                  </button>
                  <div className="panel p-5">
                    <CaseDetail case={selected} onUpdated={applyUpdate} onClose={() => setSelectedId(null)} />
                  </div>
                </section>
              )}

              <ProblemPanel
                domain="ps1_behavioral"
                title="Privileged access & insider behaviour"
                sub="Isolation-Forest anomaly scoring over per-user activity windows (CERT)."
                cases={state.ps1}
                onSelect={selectAndScroll}
              />
              <ProblemPanel
                domain="ps2_transaction"
                title="Transaction fraud & telemetry"
                sub="Gradient-boosted fraud scoring with SHAP drivers over transactions (PaySim)."
                cases={state.ps2}
                onSelect={selectAndScroll}
              />
            </>
          )}

          {view === "quantum" && <QuantumView />}
        </main>
      )}

      <footer className="mt-auto border-t rule pt-4 text-[13px] leading-relaxed text-chalk-faint">
        Live boundary: models run in-process on ingest and score each event live. Raw log →
        feature engineering remains an offline batch stage. PS1 uses the CERT insider-threat
        dataset; PS2 uses the PaySim transaction dataset. PS1 and PS2 are independent
        systems — there is no cross-domain correlation.
      </footer>
    </div>
  );
}
