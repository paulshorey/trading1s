import { useEffect, useRef, useState } from "react";
import { ApiError, api } from "@/api";
import {
  buildInspectQuery,
  writeApi,
  type Annotation,
  type ComparisonResponse,
  type DerivedPivotSeries,
  type InspectResponse,
  type Pins,
  type PivotFrame,
  type PivotSensitivity,
  type Polarity,
} from "@/seconds/data";

export type CopyHandle = {
  seq: number;
  controller: AbortController;
  isCurrent: () => boolean;
};

export type CopyCoordinator = {
  begin: () => CopyHandle;
  claim: () => number;
  cancel: () => void;
  isCurrent: (seq: number) => boolean;
};

function canonicalPins(pins: Pins): Record<string, string> {
  return Object.fromEntries(
    Object.keys(pins)
      .sort()
      .map((k) => [k, pins[k]]),
  );
}

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

export type LiveBounds = {
  start: number;
  end: number;
  step: number;
  pinned: number | null;
  lastVisibleT: number | null;
};

export function SnapshotDrawer({
  product,
  start,
  end,
  step,
  candle,
  selected,
  pinned,
  where,
  pivots,
  pivotSensitivity,
  derivedPivots,
  run,
  pins,
  getLiveBounds,
  initialSnapshot,
  copyCoordinator,
  onClose,
}: {
  product: string;
  start: number;
  end: number;
  step: number;
  candle: string;
  selected: string[];
  pinned: number | null;
  where: string;
  pivots: PivotFrame;
  pivotSensitivity?: PivotSensitivity;
  derivedPivots?: DerivedPivotSeries;
  run: string;
  pins: Pins;
  getLiveBounds?: () => LiveBounds;
  initialSnapshot?: InspectResponse;
  copyCoordinator: CopyCoordinator;
  onClose: () => void;
}) {
  const [note, setNote] = useState("");
  const [includeSeries, setIncludeSeries] = useState(false);
  const [snapshot, setSnapshot] = useState<InspectResponse | undefined>(
    initialSnapshot,
  );
  const [status, setStatus] = useState(
    initialSnapshot
      ? "Clipboard unavailable; copy from the preview below."
      : "",
  );
  const [busy, setBusy] = useState(false);
  const ownSeqRef = useRef(0);
  const buildSeqRef = useRef(0);
  const activeCopyRef = useRef<CopyHandle | null>(null);
  const coordinatorRef = useRef(copyCoordinator);
  coordinatorRef.current = copyCoordinator;

  useEffect(() => {
    return () => {
      ownSeqRef.current += 1;
      buildSeqRef.current += 1;
      const active = activeCopyRef.current;
      if (active) {
        active.controller.abort();
        activeCopyRef.current = null;
        if (coordinatorRef.current.isCurrent(active.seq)) {
          coordinatorRef.current.cancel();
        }
      }
    };
  }, []);

  useEffect(() => {
    if (initialSnapshot) {
      ownSeqRef.current += 1;
      buildSeqRef.current += 1;
      if (activeCopyRef.current) {
        activeCopyRef.current.controller.abort();
        activeCopyRef.current = null;
      }
      setBusy(false);
      setSnapshot(initialSnapshot);
      setStatus("Clipboard unavailable; copy from the preview below.");
    }
  }, [initialSnapshot]);

  async function loadSnapshot(copyAfter: boolean) {
    const ownSeq = ++ownSeqRef.current;
    const buildSeq = ++buildSeqRef.current;
    const handle = copyCoordinator.begin();
    activeCopyRef.current = handle;
    setBusy(true);
    setStatus("");
    try {
      const live = getLiveBounds?.();
      const q = buildInspectQuery({
        product,
        start: live ? live.start : start,
        end: live ? live.end : end,
        step: live ? live.step : step,
        candle,
        selected,
        pinned: live ? live.pinned : pinned,
        where,
        pivots,
        pivotSensitivity,
        derivedPivots,
        run,
        pins,
        note,
        includeSeries,
      });
      const data = await api<InspectResponse>("seconds/inspect?" + q, {
        signal: handle.controller.signal,
      });
      if (ownSeq !== ownSeqRef.current || !handle.isCurrent()) return;
      setSnapshot(data);
      if (copyAfter) {
        const ok = await copyText(data.markdown);
        if (ownSeq !== ownSeqRef.current || !handle.isCurrent()) return;
        setStatus(
          ok
            ? "Copied Markdown snapshot to clipboard."
            : "Clipboard unavailable; copy from the preview below.",
        );
      }
    } catch (err) {
      if (ownSeq !== ownSeqRef.current || !handle.isCurrent()) return;
      setStatus(String(err));
    } finally {
      if (activeCopyRef.current === handle) activeCopyRef.current = null;
      if (buildSeq === buildSeqRef.current) setBusy(false);
    }
  }

  return (
    <section className="ai-drawer" aria-label="AI Snapshot">
      <header className="ai-drawer-head">
        <strong>AI Snapshot</strong>
        <button type="button" onClick={onClose}>
          Close
        </button>
      </header>
      <p className="ai-help">
        Captures the exact pinned decision second, 1s raw price summary, input
        turning points, state transitions, calendar events, and a CLI command so
        an AI agent sees the exact data you are looking at.
      </p>
      <label className="ai-field">
        <span>Developer note (included in snapshot)</span>
        <textarea
          rows={2}
          placeholder="e.g. RSI made a higher low around 15:10 while price swept the prior low"
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
      </label>
      <div className="ai-actions">
        <label className="ai-check">
          <input
            type="checkbox"
            checked={includeSeries}
            onChange={(e) => setIncludeSeries(e.target.checked)}
          />
          <span>Include sampled rows</span>
        </label>
        <button
          type="button"
          disabled={busy}
          onClick={() => void loadSnapshot(true)}
        >
          {busy ? "Building…" : "Build & Copy Markdown"}
        </button>
        {snapshot && (
          <button
            type="button"
            onClick={async () => {
              const ownSeq = ++ownSeqRef.current;
              buildSeqRef.current += 1;
              activeCopyRef.current = null;
              setBusy(false);
              const copySeq = copyCoordinator.claim();
              const ok = await copyText(snapshot.meta.inspect_command);
              if (
                ownSeq !== ownSeqRef.current ||
                !copyCoordinator.isCurrent(copySeq)
              )
                return;
              setStatus(
                ok ? "Copied CLI command." : snapshot.meta.inspect_command,
              );
            }}
          >
            Copy CLI command
          </button>
        )}
      </div>
      {status && (
        <p className="ai-status" role="status">
          {status}
        </p>
      )}
      {snapshot && (
        <textarea
          className="ai-preview"
          readOnly
          rows={12}
          aria-label="Snapshot Markdown preview"
          value={snapshot.markdown}
        />
      )}
    </section>
  );
}

export function CasebookDrawer({
  product,
  start,
  end,
  step,
  candle,
  selected,
  pinned,
  lastVisibleT,
  where,
  pivots,
  pivotSensitivity,
  derivedPivots,
  run,
  pins,
  getLiveBounds,
  annotations,
  annotationsError,
  annotationsLoading,
  annVersion,
  writeBusy: externalWriteBusy,
  writeError,
  onClearWriteError,
  onReloadAnnotations,
  onAnnotationWrite,
  getPendingSaveId,
  markPendingSaveUnresolved,
  clearPendingSaveId,
  clearPendingSaveById,
  restorePendingSaves,
  copyCoordinator,
  onJump,
  onApplyWhere,
  onClose,
}: {
  product: string;
  start: number;
  end: number;
  step: number;
  candle: string;
  selected: string[];
  pinned: number | null;
  lastVisibleT: number | null;
  where: string;
  pivots: PivotFrame;
  pivotSensitivity: PivotSensitivity;
  derivedPivots: DerivedPivotSeries;
  run: string;
  pins: Pins;
  getLiveBounds?: () => LiveBounds;
  annotations: Annotation[];
  annotationsError?: string;
  annotationsLoading: boolean;
  annVersion: number;
  writeBusy: boolean;
  writeError: string | null;
  onClearWriteError: () => void;
  onReloadAnnotations: () => void;
  onAnnotationWrite: <T>(fn: () => Promise<T>) => Promise<T>;
  getPendingSaveId: (draftKey: string) => string;
  markPendingSaveUnresolved: (draftKey: string) => void;
  clearPendingSaveId: (draftKey: string, force?: boolean) => void;
  clearPendingSaveById: (
    annotationId: string,
  ) => [string, { id: string; unresolved: boolean }][];
  restorePendingSaves: (
    entries: [string, { id: string; unresolved: boolean }][],
  ) => void;
  copyCoordinator: CopyCoordinator;
  onJump: (ann: Annotation) => void;
  onApplyWhere: (condition: string) => void;
  onClose: () => void;
}) {
  const [tag, setTag] = useState("");
  const [polarity, setPolarity] = useState<Polarity>("positive");
  const [note, setNote] = useState("");
  const [filterTag, setFilterTag] = useState("");
  const [status, setStatus] = useState("");
  const [pendingOp, setPendingOp] = useState<
    "save" | "delete" | "compare" | null
  >(null);
  const [comparison, setComparison] = useState<{
    key: string;
    data: ComparisonResponse;
  }>();
  const activeOpRef = useRef(0);
  const compareAbortRef = useRef<AbortController | null>(null);
  const writeBusy =
    externalWriteBusy || pendingOp === "save" || pendingOp === "delete";
  const busy = writeBusy || pendingOp === "compare";

  useEffect(() => {
    return () => {
      activeOpRef.current += 1;
      compareAbortRef.current?.abort();
      compareAbortRef.current = null;
    };
  }, []);

  const existingTags = [...new Set(annotations.map((a) => a.tag))].sort();
  const activeTag = filterTag || existingTags[0] || "";
  const comparisonKey = JSON.stringify({
    product,
    tag: activeTag,
    columns: [...selected].sort(),
    pins,
    annVersion,
  });
  const comparisonKeyRef = useRef(comparisonKey);
  comparisonKeyRef.current = comparisonKey;

  useEffect(() => {
    if (compareAbortRef.current) {
      compareAbortRef.current.abort();
      compareAbortRef.current = null;
      activeOpRef.current += 1;
      setPendingOp((prev) => (prev === "compare" ? null : prev));
    }
    setComparison((prev) =>
      prev && prev.key === comparisonKey ? prev : undefined,
    );
  }, [comparisonKey]);
  const activeComparison =
    comparison && comparison.key === comparisonKey
      ? comparison.data
      : undefined;
  const visible = filterTag
    ? annotations.filter((a) => a.tag === filterTag)
    : annotations;

  function cancelCompare() {
    compareAbortRef.current?.abort();
    compareAbortRef.current = null;
    if (pendingOp === "compare") {
      activeOpRef.current += 1;
      setPendingOp(null);
    }
    setComparison(undefined);
  }

  function beginOperation(kind: "save" | "delete" | "compare"): number {
    compareAbortRef.current?.abort();
    compareAbortRef.current = null;
    const op = ++activeOpRef.current;
    setComparison(undefined);
    setPendingOp(kind);
    setStatus("");
    onClearWriteError();
    return op;
  }

  function finishOperation(op: number) {
    if (op === activeOpRef.current) {
      setPendingOp(null);
    }
  }

  async function save() {
    if (writeBusy) return;
    const cleanTag = tag.trim().toLowerCase();
    if (!cleanTag) {
      setStatus("Enter a tag name (e.g. rsi_hl_bull_div).");
      return;
    }
    const live = getLiveBounds?.();
    const saveStart = live ? live.start : start;
    const saveEnd = live ? live.end : end;
    const saveStep = live ? live.step : step;
    const savePinned = live ? live.pinned : pinned;
    const inWindowPin =
      savePinned !== null && savePinned > saveStart && savePinned <= saveEnd
        ? savePinned
        : null;
    const fallbackEnd = saveEnd > saveStart ? saveEnd : null;
    const targetAt = inWindowPin ?? fallbackEnd;
    if (targetAt === null) {
      setStatus("Pin a decision second or zoom to an active session first.");
      return;
    }
    const cleanNote = note.trim();
    const sortedPins = canonicalPins(pins);
    const hasPivotMode = Boolean(pivots || derivedPivots);
    const draft = {
      product,
      tag: cleanTag,
      polarity,
      note: cleanNote,
      start: saveStart,
      end: saveEnd,
      at: targetAt,
      candle,
      step: saveStep,
      columns: selected,
      where: where || null,
      ...(pivots ? { pivots } : {}),
      ...(hasPivotMode && pivotSensitivity !== 1
        ? { pivot_sensitivity: pivotSensitivity }
        : {}),
      ...(derivedPivots ? { derived_pivots: derivedPivots } : {}),
      ...(run ? { run } : {}),
      pins: sortedPins,
    };
    const draftKey = JSON.stringify(draft);
    const id = getPendingSaveId(draftKey);
    const op = beginOperation("save");
    try {
      await onAnnotationWrite(() =>
        writeApi<Annotation>("seconds/annotations", "POST", { id, ...draft }),
      );
      clearPendingSaveId(draftKey);
      if (op !== activeOpRef.current) return;
      setNote("");
      setFilterTag(cleanTag);
      setStatus(`Saved ${polarity} example under #${cleanTag}.`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        // Server confirmed this id already belongs to different content.
        clearPendingSaveId(draftKey, true);
      } else if (
        err instanceof ApiError &&
        err.status >= 400 &&
        err.status < 500 &&
        err.status !== 408 &&
        err.status !== 429
      ) {
        // Drop a first-attempt validation failure, but keep an already-unresolved id
        // (from an earlier lost-response attempt) across transient 4xx retry rejections.
        clearPendingSaveId(draftKey, false);
      } else {
        markPendingSaveUnresolved(draftKey);
      }
      if (op === activeOpRef.current) setStatus(String(err));
    } finally {
      finishOperation(op);
    }
  }

  async function remove(id: string) {
    if (writeBusy) return;
    // Fence any pending save retry for `id` immediately so a lost DELETE followed by a slow
    // or failed list reload can never reuse the deleted/deleting id on a subsequent Save.
    const fenced = clearPendingSaveById(id);
    const op = beginOperation("delete");
    try {
      await onAnnotationWrite(() =>
        writeApi(
          "seconds/annotations?" + new URLSearchParams({ id }),
          "DELETE",
        ),
      );
    } catch (err) {
      if (
        err instanceof ApiError &&
        err.status >= 400 &&
        err.status < 500 &&
        err.status !== 404 &&
        err.status !== 408 &&
        err.status !== 429
      ) {
        // Definitive client rejection before deleting: record stays on disk, so restore
        // the pending id to avoid creating a duplicate on a subsequent Save retry.
        restorePendingSaves(fenced);
      }
      if (op === activeOpRef.current) setStatus(String(err));
    } finally {
      finishOperation(op);
    }
  }

  async function compare(targetTag: string) {
    if (busy) return;
    const op = beginOperation("compare");
    const copyHandle = copyCoordinator.begin();
    const controller = copyHandle.controller;
    compareAbortRef.current = controller;
    const reqKey = JSON.stringify({
      product,
      tag: targetTag,
      columns: [...selected].sort(),
      pins,
      annVersion,
    });
    try {
      const q = new URLSearchParams({
        tag: targetTag,
        product,
        pins: JSON.stringify(pins),
      });
      if (selected.length) q.set("columns", selected.join(","));
      const data = await api<ComparisonResponse>(
        "seconds/annotations/compare?" + q,
        { signal: controller.signal },
      );
      if (
        op !== activeOpRef.current ||
        !copyHandle.isCurrent() ||
        reqKey !== comparisonKeyRef.current
      )
        return;
      setComparison({ key: reqKey, data });
      const ok = await copyText(data.markdown);
      if (
        op !== activeOpRef.current ||
        !copyHandle.isCurrent() ||
        reqKey !== comparisonKeyRef.current
      )
        return;
      setStatus(
        ok
          ? `Generalized #${targetTag} and copied Markdown for AI.`
          : `Generalized #${targetTag}; copy from the preview below.`,
      );
    } catch (err) {
      if (!copyHandle.isCurrent() || op !== activeOpRef.current) return;
      setComparison(undefined);
      setStatus(String(err));
    } finally {
      if (compareAbortRef.current === controller) {
        compareAbortRef.current = null;
      }
      finishOperation(op);
    }
  }

  return (
    <section className="ai-drawer" aria-label="Pattern Casebook">
      <header className="ai-drawer-head">
        <strong>Pattern Casebook ({annotations.length})</strong>
        <button type="button" onClick={onClose}>
          Close
        </button>
      </header>
      <p className="ai-help">
        Tag positive setups and false-positive look-alikes on development dates.
        Click a candle first to pin an exact trigger second, then generalize a
        tag into separating inputs and candidate clauses.
      </p>
      <div className="ai-form-row">
        <input
          list="casebook-tags"
          placeholder="Tag (e.g. rsi_hl_bull_div)"
          aria-label="Pattern tag"
          value={tag}
          onChange={(e) => setTag(e.target.value)}
        />
        <datalist id="casebook-tags">
          {existingTags.map((t) => (
            <option key={t} value={t} />
          ))}
        </datalist>
        <select
          aria-label="Example polarity"
          value={polarity}
          onChange={(e) => setPolarity(e.target.value as Polarity)}
        >
          <option value="positive">Positive setup</option>
          <option value="negative">False positive</option>
          <option value="note">Note</option>
        </select>
        <button type="button" disabled={busy} onClick={() => void save()}>
          {pinned !== null && pinned > start && pinned <= end
            ? "Tag pinned second"
            : "Tag view end"}
        </button>
      </div>
      <input
        className="ai-note-input"
        placeholder="What pattern or sequence do you see here?"
        aria-label="Pattern note"
        value={note}
        onChange={(e) => setNote(e.target.value)}
      />
      {(status || writeError) && (
        <p className="ai-status" role={writeError ? "alert" : "status"}>
          {status || writeError}
        </p>
      )}
      {existingTags.length > 0 && (
        <div className="ai-actions">
          <label>
            Filter{" "}
            <select
              value={filterTag}
              onChange={(e) => {
                cancelCompare();
                setFilterTag(e.target.value);
              }}
            >
              <option value="">All tags</option>
              {existingTags.map((t) => (
                <option key={t} value={t}>
                  #{t}
                </option>
              ))}
            </select>
          </label>
          {(filterTag || existingTags[0]) && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void compare(filterTag || existingTags[0])}
            >
              Compare #{filterTag || existingTags[0]} & Copy for AI
            </button>
          )}
        </div>
      )}
      {activeComparison && (
        <div className="ai-comparison">
          <div className="ai-actions">
            <strong>
              #{activeComparison.tag}: {activeComparison.counts.positive} pos /{" "}
              {activeComparison.counts.negative} neg
            </strong>
            {activeComparison.candidate_condition &&
              (activeComparison.candidate_coverage?.positive_matched ?? 0) >
                0 && (
                <button
                  type="button"
                  onClick={() =>
                    onApplyWhere(activeComparison.candidate_condition!)
                  }
                >
                  Test candidate in Find where
                </button>
              )}
          </div>
          {activeComparison.candidate_condition && (
            <code className="ai-code">
              {activeComparison.candidate_condition}
            </code>
          )}
          {activeComparison.candidate_coverage && (
            <small className="ai-help">
              Matches {activeComparison.candidate_coverage.positive_matched}/
              {activeComparison.candidate_coverage.positive_defined} evaluable
              positive ({activeComparison.candidate_coverage.positive_missing}{" "}
              missing, {activeComparison.candidate_coverage.positive_ineligible}{" "}
              ineligible)
              {activeComparison.candidate_coverage.negative_total > 0
                ? ` · ${activeComparison.candidate_coverage.negative_matched}/${activeComparison.candidate_coverage.negative_defined} evaluable negative (${activeComparison.candidate_coverage.negative_missing} missing, ${activeComparison.candidate_coverage.negative_ineligible} ineligible)`
                : ""}
            </small>
          )}
          {activeComparison.pin_mismatches ? (
            <small className="ai-help">
              Evaluated on current chart pins ({activeComparison.pin_mismatches}{" "}
              saved under a different revision).
            </small>
          ) : null}
          <textarea
            className="ai-preview"
            readOnly
            rows={8}
            aria-label="Comparison Markdown preview"
            value={activeComparison.markdown}
          />
        </div>
      )}
      <div className="ai-ann-list">
        {annotationsError ? (
          <div className="ai-actions" role="alert">
            <span className="ai-status">{annotationsError}</span>
            <button type="button" onClick={onReloadAnnotations}>
              Retry
            </button>
          </div>
        ) : annotationsLoading ? (
          <p className="input-empty">Loading annotations…</p>
        ) : visible.length === 0 ? (
          <p className="input-empty">No saved annotations for {product} yet.</p>
        ) : (
          visible.map((ann) => (
            <div key={ann.id} className="ai-ann-row">
              <button
                type="button"
                className="ai-ann-jump"
                onClick={() => onJump(ann)}
              >
                <span className={`ai-pill ai-pill-${ann.polarity}`}>
                  {ann.polarity === "positive"
                    ? "+"
                    : ann.polarity === "negative"
                      ? "−"
                      : "•"}
                </span>
                <span>
                  <strong>#{ann.tag}</strong> · {ann.at_utc.slice(0, 19)}{" "}
                  {ann.symbol ?? ""}
                  {ann.note ? <small> — {ann.note}</small> : null}
                </span>
              </button>
              <button
                type="button"
                className="ai-ann-del"
                disabled={writeBusy}
                aria-label={`Delete annotation ${ann.id}`}
                onClick={() => void remove(ann.id)}
              >
                ×
              </button>
            </div>
          ))
        )}
      </div>
    </section>
  );
}
