// Exact sums of a widget's value field (Issue #1473). A Decimal column arrives from Prisma as a decimal.js instance and
// an Int column as a number; adding them as JavaScript numbers would pick up binary rounding error (0.1 + 0.2). The
// values are added as scaled BigInts instead, read from their decimal text. Pure and free of generated imports (no
// Prisma.Decimal), so the unit tests run on a clean checkout.

const DECIMAL_TEXT = /^([+-]?)(\d*)(?:\.(\d*))?(?:e([+-]?\d+))?$/i;

/** A value as an exact scaled integer: `units / 10^scale`. Null for null, undefined and text that is not a number. */
function toScaled(value: unknown): { units: bigint; scale: number } | null {
  if (value === null || value === undefined) return null;
  if (typeof value === 'bigint') return { units: value, scale: 0 };
  if (typeof value === 'number' && !Number.isFinite(value)) return null;
  const text = String(value).trim();
  const m = DECIMAL_TEXT.exec(text);
  if (!m || (m[2] === '' && (m[3] ?? '') === '')) return null;
  const [, sign, intPart, fracPart = '', expPart] = m;
  let digits = `${intPart}${fracPart}` || '0';
  let scale = fracPart.length - (expPart ? Number(expPart) : 0);
  if (scale < 0) {
    digits += '0'.repeat(-scale);
    scale = 0;
  }
  const units = BigInt(digits);
  return { units: sign === '-' ? -units : units, scale };
}

const pow10 = (n: number) => BigInt(10) ** BigInt(n);

/** Text of `units / 10^scale`, without trailing fraction zeros. */
function scaledText(units: bigint, scale: number): string {
  const negative = units < BigInt(0);
  const abs = negative ? -units : units;
  let text = abs.toString();
  if (scale > 0) {
    text = text.padStart(scale + 1, '0');
    const intPart = text.slice(0, text.length - scale);
    const fracPart = text.slice(text.length - scale).replace(/0+$/, '');
    text = fracPart ? `${intPart}.${fracPart}` : intPart;
  }
  return negative && text !== '0' ? `-${text}` : text;
}

/** Adds values exactly. A null value (an empty column) adds nothing. */
export class ValueSum {
  private units = BigInt(0);
  private scale = 0;

  add(value: unknown): this {
    const v = toScaled(value);
    if (!v) return this;
    if (v.scale > this.scale) {
      this.units *= pow10(v.scale - this.scale);
      this.scale = v.scale;
    }
    this.units += v.units * pow10(this.scale - v.scale);
    return this;
  }

  toString(): string {
    return scaledText(this.units, this.scale);
  }

  /** The sum as a number for the chart: exact up to the precision a JavaScript number has. */
  toNumber(): number {
    return Number(this.toString());
  }
}

/** One aggregated value (a `_sum` of Prisma's groupBy: Decimal, number or null) as a number; null is 0. */
export function sumValueToNumber(value: unknown): number {
  return new ValueSum().add(value).toNumber();
}
