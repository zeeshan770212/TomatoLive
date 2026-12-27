import type { MenuItem } from "./api";

/** One dish as chosen. The same dish with other choices is another line. */
export type Line = { item: string; options: string[]; count: number };
export type Picked = { line: Line; item: MenuItem; names: string[]; price: number };

export const sameLine = (a: Line, item: string, options: string[]) =>
  a.item === item && a.options.length === options.length && a.options.every((o) => options.includes(o));

export const hasSizes = (item: MenuItem) => item.option_groups.some((g) => g.sets_price);
/** What the choices are added to. A size brings its own price. */
export const basePrice = (item: MenuItem) => (hasSizes(item) ? 0 : item.price);

/** The line with today's names and price, or null if it can no longer be ordered as chosen. */
export function pick(line: Line, menu: MenuItem[]): Picked | null {
  const item = menu.find((i) => i.id === line.item);
  if (!item) return null;
  const chosen = item.option_groups.flatMap((g) => {
    const mine = g.options.filter((o) => o.is_available && line.options.includes(o.id));
    return mine.length < g.min_choices || mine.length > g.max_choices ? [null] : mine;
  });
  if (chosen.includes(null) || chosen.length !== line.options.length) return null;
  const real = chosen.filter((o) => o !== null);
  return { line, item, names: real.map((o) => o.name), price: real.reduce((sum, o) => sum + o.price, basePrice(item)) };
}
