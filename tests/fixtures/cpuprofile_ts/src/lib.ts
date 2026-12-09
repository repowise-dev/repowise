
// leading comment lines
interface Shape { a: number; b: string }

type Alias = { c: number }

/** doc */
export function heavy(n: number): number {
  let s = 0;
  for (let i = 0; i < n; i++) { s += Math.sqrt(i) * Math.sin(i); }
  return s;
}

export class Kls {
  private readonly k: number = 1;

  method(n: number): number {
    return heavy(n) + this.k;
  }

  async later(
    n: number,
  ): Promise<number> {
    return this.method(n);
  }
}

export const arrow = (n: number): number => new Kls().method(n);

export function mapper(n: number): number {
  return [1, 2, 3].map((x) => heavy(n * x)).reduce((a, b) => a + b, 0);
}

export function generic<
  T,
>(x: T, n: number): number {
  return arrow(n);
}

