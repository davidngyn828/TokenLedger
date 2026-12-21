/**
 * Money handling. The API sends every dollar amount as an exact decimal string ("1234.560000").
 * We never parse those into floats for display: they are converted to integer micro-dollars (BigInt),
 * rounded half away from zero, and formatted from that. `toChartNumber` is the one deliberate float
 * conversion and is only for plotting positions, never for text.
 */

const MICRO = 1_000_000n;

export function toMicros(s: string | null | undefined): bigint {
  if (s == null || s === "") return 0n;
  const m = /^(-?)(\d+)(?:\.(\d+))?$/.exec(s.trim());
  if (!m) throw new Error(`not a decimal string: ${s}`);
  const [, sign, whole, frac = ""] = m;
  const micros = BigInt(whole) * MICRO + BigInt((frac + "000000").slice(0, 6));
  return sign ? -micros : micros;
}

export function sumMicros(values: Array<string | null | undefined>): bigint {
  return values.reduce<bigint>((a, v) => a + toMicros(v), 0n);
}

function group(n: bigint): string {
  return n.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/** Format a micro-dollar amount with `dp` decimals (0, 2 or 6), rounding half away from zero. */
export function formatMicros(micros: bigint, dp: 0 | 2 | 6 = 2): string {
  const neg = micros < 0n;
  const abs = neg ? -micros : micros;
  const unit = 10n ** BigInt(6 - dp); // micro-units per displayed unit
  const rounded = (abs + unit / 2n) / unit;
  const scale = 10n ** BigInt(dp);
  const whole = rounded / scale;
  const frac = dp === 0 ? "" : "." + (rounded % scale).toString().padStart(dp, "0");
  const out = `$${group(whole)}${frac}`;
  return neg && rounded !== 0n ? `-${out}` : out;
}

export function usd(s: string | null | undefined, dp: 0 | 2 | 6 = 2): string {
  return formatMicros(toMicros(s), dp);
}

/** Compact axis label, e.g. $12.3k. Display only. */
export function usdCompact(s: string | null | undefined): string {
  const m = toMicros(s);
  const abs = m < 0n ? -m : m;
  const sign = m < 0n ? "-" : "";
  if (abs >= 1_000_000_000n) return `${sign}$${(Number(abs / 1_000_000n) / 1000).toFixed(1).replace(/\.0$/, "")}k`;
  return formatMicros(m, 0);
}

export function toChartNumber(s: string | null | undefined): number {
  return Number(toMicros(s)) / 1e6;
}

export function pct(s: string | null | undefined, dp = 1): string {
  if (s == null) return "–";
  return `${Number(s).toFixed(dp)}%`;
}
