import { useState, type ReactNode } from "react";
import { PageLayout } from "@/PageLayout";
import {
  sessionOpenView,
  useData,
  useLocation,
  useTimelineView,
  viewBounds,
  warmupDetail,
  type SessionWarmup,
  type Timeline,
} from "@/seconds/data";

export function Inventory({
  timeline,
  product,
  productPicker,
  navigation,
}: {
  timeline: Timeline;
  product: string;
  productPicker: ReactNode;
  navigation: ReactNode;
}) {
  const { sessions, pins } = timeline;
  const { axis, hash, initial } = useTimelineView(sessions);
  const [view, setView] = useState(initial);
  const [filter, setFilter] = useState("");
  const [readinessDay, setReadinessDay] = useState(() => {
    const center = axis.toT((initial.u0 + initial.u1) / 2);
    return (
      sessions.find((s) =>
        s.segments.some(([a, b]) => a <= center && center <= b),
      ) ?? sessions[0]
    ).day;
  });
  const priorSessions = useData<Record<string, SessionWarmup>>(
    "seconds/warmup?" +
      new URLSearchParams({
        product,
        day: readinessDay,
        pins: JSON.stringify(pins),
      }),
  );
  const { start, end } = viewBounds(axis, view);
  useLocation({
    product,
    start,
    end,
    selected: hash.get("c")?.split(","),
    candle: hash.get("candle") ?? undefined,
    pins,
  });
  const items = Object.entries(timeline.features).filter(([name, feature]) =>
    (name + " " + feature.description)
      .toLowerCase()
      .includes(filter.toLowerCase()),
  );
  return (
    <PageLayout
      navigation={navigation}
      className="inventory-main"
      notice={priorSessions?.error && <p role="alert">{priorSessions.error}</p>}
    >
      <div className="catalog">
        <h1>Training inputs</h1>
        <div className="inventory-controls">
          {productPicker}
          <label>
            History at session open{" "}
            <select
              value={readinessDay}
              onChange={(e) => {
                const session = sessions.find((s) => s.day === e.target.value);
                if (!session) return;
                setReadinessDay(session.day);
                setView(sessionOpenView(axis, session));
              }}
            >
              {sessions.map((s) => (
                <option key={s.day} value={s.day}>
                  {s.day} · {s.symbol ?? "No selected delivery"}
                </option>
              ))}
            </select>
          </label>
        </div>
        <input
          aria-label="Filter inventory"
          placeholder="Find an input"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
        <div className="catalog-table">
          <table>
            <thead>
              <tr>
                <th>Input</th>
                <th>Definition</th>
                <th>Ready when</th>
                <th>Unit</th>
              </tr>
            </thead>
            <tbody>
              {items.map(([name, f]) => (
                <tr key={name}>
                  <td>
                    <a
                      href={
                        "/signals/#" +
                        new URLSearchParams({
                          p: product,
                          c: name,
                          pins: JSON.stringify(timeline.pins),
                          a: String(start),
                          b: String(end),
                        })
                      }
                    >
                      {name}
                    </a>
                  </td>
                  <td>{f.description}</td>
                  <td>
                    {f.readiness}
                    {warmupDetail(priorSessions?.data?.[name])}
                    {priorSessions?.data?.[name]?.history_from && (
                      <div>
                        For a fresh build, include history from{" "}
                        {priorSessions.data[name].history_from}.
                      </div>
                    )}
                  </td>
                  <td>{f.unit}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </PageLayout>
  );
}
