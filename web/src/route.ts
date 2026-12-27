import { useEffect, useRef, useState } from "react";
import { api, type Point, type Role, type Status } from "./api";
import type { Line } from "./LiveMap";

export type Turn = {
  at: number;
  turn: "STRAIGHT" | "SLIGHT_LEFT" | "LEFT" | "SHARP_LEFT" | "SLIGHT_RIGHT" | "RIGHT" | "SHARP_RIGHT" | "UTURN" | "ROUNDABOUT";
  road: string | null;
  exit: number | null;
};
type Leg = { to: "RESTAURANT" | "CUSTOMER"; points: [number, number][]; distance_m: number; by_road: boolean; turns: Turn[] };
export type Way = { lines: Line[]; /** To the next stop, along the road if it is known. */ metres: number | null;
  /** The turns still to come on the way to the next stop, with the distance to each. */
  turns: (Turn & { metres: number })[];
  /** Off the route, while a new one is on its way. */
  lost: boolean;
};

const EARTH = 6_371_000;
const RAD = Math.PI / 180;
const OFF_ROUTE_M = 80;

/**
 * The part of a route still ahead, and how far from it `at` is. `from` is the point after which the
 * rider was last seen: a way that comes back along the same street must not jump to its later part.
 */
export function ahead(points: Point[], at: Point, from = 1) {
  const kx = EARTH * RAD * Math.cos(at.lat * RAD);
  const ky = EARTH * RAD;
  const flat = points.map((p) => [(p.lng - at.lng) * kx, (p.lat - at.lat) * ky] as const);
  let off = Infinity;
  let best = Infinity;
  let run = 0;
  let next = from;
  let joined = points[0]!;
  let first = 0;
  for (let i = from; i < flat.length; i++) {
    const [ax, ay] = flat[i - 1]!;
    const [bx, by] = flat[i]!;
    const length2 = (bx - ax) ** 2 + (by - ay) ** 2;
    const t = length2 ? Math.max(0, Math.min(1, -(ax * (bx - ax) + ay * (by - ay)) / length2)) : 0;
    const x = ax + t * (bx - ax);
    const y = ay + t * (by - ay);
    const away = Math.hypot(x, y);
    const cost = away + run * 0.02;
    run += Math.sqrt(length2);
    if (cost < best) {
      best = cost;
      off = away;
      next = i;
      joined = { lat: at.lat + y / ky, lng: at.lng + x / kx };
      first = Math.hypot(bx - x, by - y);
    }
  }
  let metres = first;
  const until = new Map([[next, first]]); // the distance to each point still ahead
  for (let i = next + 1; i < flat.length; i++) {
    metres += Math.hypot(flat[i]![0] - flat[i - 1]![0], flat[i]![1] - flat[i - 1]![1]);
    until.set(i, metres);
  }
  return { points: [at, joined, ...points.slice(next)], off, metres, next, until };
}

/** An order's remaining way. Asked for again only when it changes or the rider leaves it. */
export function useRoute(role: Role, orderId: string | null, status: Status | null, rider: Point | null): Way {
  const [legs, setLegs] = useState<Leg[]>([]);
  const asked = useRef(0);
  const passed = useRef({ legs, next: 1 });
  const [again, setAgain] = useState(0);
  const live = orderId !== null && status !== "DELIVERED" && status !== "CANCELLED";
  const known = rider !== null;
  useEffect(() => {
    setLegs([]);
  }, [orderId, status, known]);
  useEffect(() => {
    if (!live) return;
    let stale = false;
    asked.current = Date.now();
    api<{ legs: Leg[] }>(role, `/orders/${orderId}/route`).then(
      (reply) => stale || setLegs(reply.legs),
      () => undefined, // the pins still show; the next change asks again
    );
    return () => {
      stale = true;
    };
  }, [role, orderId, status, known, live, again]);

  const [first, ...rest] = legs.map((leg) => ({ ...leg, points: leg.points.map(([lat, lng]) => ({ lat, lng })) }));
  if (passed.current.legs !== legs) passed.current = { legs, next: 1 };
  const left = first && rider ? ahead(first.points, rider, passed.current.next) : null;
  const straight = !!first && !first.by_road;
  const lost = !!left && !straight && left.off > OFF_ROUTE_M;
  if (left && !lost) passed.current.next = left.next;
  useEffect(() => {
    if (!lost && !straight) return;
    // Straight lines may mean that routing is briefly down, or was never set up: ask rarely.
    const wait = lost ? 10_000 : 120_000;
    const timer = setTimeout(() => setAgain((n) => n + 1), Math.max(0, asked.current + wait - Date.now()));
    return () => clearTimeout(timer);
  }, [lost, straight, again]);

  if (!live || !first) return { lines: [], metres: null, turns: [], lost: false };
  // A straight line always starts at the rider; there is no road to have left.
  const points = !left ? first.points : straight ? [rider!, first.points.at(-1)!] : left.points;
  return {
    lines: [
      { points, solid: first.by_road, later: !rider },
      ...rest.map((leg) => ({ points: leg.points, solid: leg.by_road, later: true })),
    ],
    metres: left && !straight ? left.metres : null,
    turns: left && !lost ? first.turns.flatMap((t) => (left.until.has(t.at) ? [{ ...t, metres: left.until.get(t.at)! }] : [])) : [],
    lost,
  };
}
