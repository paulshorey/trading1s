import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "@/api";
import { PageLayout } from "@/PageLayout";
import "@/style.css";

type BarJob = {
  product: string;
  job_id: string;
  start: string;
  end_exclusive: string;
  bytes: number;
  observed_outrights: {
    first_utc: string;
    last_utc: string;
    observed_days: number;
  } | null;
  condition_days: Record<string, number>;
};

function App() {
  const [jobs, setJobs] = useState<BarJob[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api<BarJob[]>("catalog")
      .then(setJobs)
      .catch((e: Error) => setError(e.message));
  }, []);
  return (
    <PageLayout
      notice={
        error ? (
          <p role="alert">{error}</p>
        ) : jobs === null ? (
          <p role="status">Loading catalog…</p>
        ) : jobs.length === 0 ? (
          <p role="status">No OHLCV-1s jobs found in the local archive.</p>
        ) : null
      }
      navigation={
        <>
          <a className="site-brand" href="/" aria-current="page">
            Trading1s
          </a>
          <a href="/inventory/">Inventory</a>
          <a href="/signals/">Decision explorer</a>
        </>
      }
    >
      <div className="shell">
        <section className="intro">
          <div>
            <h1>Futures data catalog</h1>
            <p className="muted">
              Databento OHLCV-1s · Requested UTC ranges and dataset conditions
            </p>
          </div>
        </section>
        {jobs && jobs.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Product</th>
                  <th>Requested start (UTC)</th>
                  <th>Requested end (exclusive, UTC)</th>
                  <th>Audited outright dates (UTC)</th>
                  <th>Compressed GB</th>
                  <th>Days by condition</th>
                </tr>
              </thead>
              <tbody>
                {jobs.map((job) => (
                  <tr key={job.job_id}>
                    <td>{job.product}</td>
                    <td>{job.start.slice(0, -6)}</td>
                    <td>{job.end_exclusive.slice(0, -6)}</td>
                    <td>
                      {job.observed_outrights
                        ? `${job.observed_outrights.first_utc} – ${job.observed_outrights.last_utc} (${job.observed_outrights.observed_days.toLocaleString()} days)`
                        : "Unverified"}
                    </td>
                    <td>{(job.bytes / 1e9).toFixed(2)}</td>
                    <td>
                      {Object.entries(job.condition_days)
                        .map(([key, count]) => `${key} ${count}`)
                        .join(", ")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </PageLayout>
  );
}

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
