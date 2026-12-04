export const ZONES = [
  ["UTC", "UTC"],
  ["America/Chicago", "Chicago"],
  ["America/New_York", "New York"],
  ["Europe/London", "London"],
  ["local", "This computer"],
] as const;

export type TimeKind = "time" | "seconds" | "date" | "full";

const MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");

/** Format UTC seconds in an IANA zone. The zone's own rules apply, never a fixed offset. */
export function timeFormatter(zone: string) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: zone === "local" ? undefined : zone,
    hourCycle: "h23",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  const suffix =
    zone === "UTC" ? "UTC" : (ZONES.find(([id]) => id === zone)?.[1] ?? zone);
  return (t: number, kind: TimeKind) => {
    const p: Record<string, string> = {};
    for (const part of parts.formatToParts(t * 1000)) p[part.type] = part.value;
    if (kind === "time") return `${p.hour}:${p.minute}`;
    if (kind === "seconds") return `${p.hour}:${p.minute}:${p.second}`;
    if (kind === "date")
      return `${MONTHS[Number(p.month) - 1]} ${Number(p.day)}`;
    return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second} ${suffix}`;
  };
}

/** "Nov 24", with the year on each year's first session. */
export function dayLabel(day: string, previous?: string) {
  const [year, month, date] = day.split("-").map(Number);
  const text = `${MONTHS[month - 1]} ${date}`;
  return !previous || previous.slice(0, 4) !== day.slice(0, 4)
    ? `${text} ’${String(year).slice(2)}`
    : text;
}

/** Enough decimals to write a price on the tick grid exactly (ZN trades in 64ths). */
export function tickDigits(tick: number) {
  let digits = 0;
  while (
    digits < 6 &&
    Math.abs(tick * 10 ** digits - Math.round(tick * 10 ** digits)) > 1e-9
  )
    digits++;
  return digits;
}

export function fixed(value: number | null | undefined, digits = 2) {
  return value == null ? "—" : value.toFixed(digits);
}

export function signed(value: number | null | undefined, digits = 2) {
  return value == null ? "—" : (value > 0 ? "+" : "") + value.toFixed(digits);
}

export function compact(value: number | null | undefined) {
  if (value == null) return "—";
  const size = Math.abs(value);
  if (size >= 1e6) return (value / 1e6).toFixed(2) + "M";
  if (size >= 1e4) return (value / 1e3).toFixed(1) + "k";
  return String(Math.round(value));
}

export function duration(seconds: number | null | undefined) {
  if (seconds == null) return "—";
  const s = Math.abs(Math.round(seconds));
  if (s < 90) return `${s}s`;
  if (s < 5400)
    return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
  if (s < 172800)
    return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
  return `${(s / 86400).toFixed(1)}d`;
}

export function dollars(value: number) {
  return (
    (value < 0 ? "−$" : "$") +
    Math.abs(value).toLocaleString("en-US", { maximumFractionDigits: 0 })
  );
}

export function levelName(step: number) {
  if (step >= 86400) return "1 day";
  if (step >= 3600) return `${step / 3600}h`;
  if (step >= 60) return `${step / 60}m`;
  return `${step}s`;
}

export function title(name: string) {
  const text = name.replaceAll("_", " ");
  return text
    .replace(/^us /, "US ")
    .replace(
      /\b(fomc|ecb|boj|boe|cpi|ppi|gdp|pce|eia|lbma|wmr|nyse|shfe|jolts|eci|ism|cot)\b/g,
      (m) => m.toUpperCase(),
    )
    .replace(/^./, (m) => m.toUpperCase());
}
