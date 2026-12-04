const UNITS: Record<string, string> = {
  atr: "volatility units",
  ratio: "ratio",
  log_ratio: "log ratio",
  index_0_100: "index 0–100",
  rsi_points: "RSI points",
  seconds: "seconds",
  flag: "flag",
};

/** A unit as a reader sees it. The code names volatility units `atr`. */
export const unitName = (unit: string) =>
  UNITS[unit] ?? unit.replaceAll("_", " ");
