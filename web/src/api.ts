import { useCallback, useEffect, useRef, useState } from "react";

export type Role = "CUSTOMER" | "RESTAURANT" | "RIDER" | "ADMIN";
export type Status = "PLACED" | "ACCEPTED" | "READY" | "PICKED_UP" | "DELIVERED" | "CANCELLED";
export type Point = { lat: number; lng: number };

export type Me = {
  id: string;
  role: Role;
  email: string | null;
  restaurant_id: string | null;
  restaurant: ({ name: string; address: string } & Point) | null;
  rider_id: string | null;
};
export type Restaurant = {
  id: string;
  name: string;
  address: string;
  item_count: number;
  price_from: number;
} & Point;
export type MenuItem = {
  id: string;
  name: string;
  description: string | null;
  price: number;
  is_available: boolean;
};
export type Order = {
  id: string;
  status: Status;
  total: number;
  payment_status: "PENDING" | "SUCCEEDED" | "FAILED" | "REFUNDED";
  restaurant_id: string;
  restaurant: { name: string; address: string } & Point;
  rider_id: string | null;
  items: { name: string; quantity: number; subtotal: number }[];
  delivery_address: ({ address: string | null } & Point) | null;
  customer_note: string | null;
  cancellation_reason: string | null;
  created_at: string;
  accepted_at: string | null;
  ready_at: string | null;
  picked_up_at: string | null;
  delivered_at: string | null;
  cancelled_at: string | null;
};
export type Offer = {
  offer_id: string;
  order_id: string;
  offered_at: string;
  expires_at: string;
  distance_to_pickup_m: number | null;
  total: number;
  pickup: { name: string; address: string } & Point;
  dropoff: Point;
};
export type Dashboard = {
  rider_id: string;
  capacity: number;
  accepting_orders: boolean;
  online: boolean;
  position: Point | null;
  delivered_today: number;
  server_time: string;
  offers: Offer[];
  orders: Order[];
};
export type Overview = {
  active_by_status: Partial<Record<Status, number>>;
  delivered_24h: number;
  cancelled_24h: number;
  offers_expired_24h: number;
  average_delivery_minutes_24h: number | null;
  riders_online: number;
  riders: ({ id: string; active_orders: number; capacity: number } & Point)[];
  active_orders: Order[];
};
export type Demo = { centre: Point; restaurants: { id: string; name: string }[] };

export const CITY: Point = { lat: 17.385, lng: 78.4867 };

/* One session per role, so all four apps can be open in one browser. */
const keyOf = (role: Role) => `tomato-live:${role}`;
type Saved = { token: string; expires: number };

export function tokenOf(role: Role): string | null {
  try {
    const saved = JSON.parse(localStorage.getItem(keyOf(role)) ?? "null") as Saved | null;
    return saved && saved.expires > Date.now() ? saved.token : null;
  } catch {
    return null;
  }
}

export function signOut(role: Role) {
  localStorage.removeItem(keyOf(role));
  window.dispatchEvent(new Event("session"));
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly code: string,
    readonly status: number,
  ) {
    super(message);
  }
}

type Options = { method?: string; body?: unknown; headers?: Record<string, string> };

export async function api<T>(role: Role | null, path: string, options: Options = {}): Promise<T> {
  const token = role && tokenOf(role);
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method: options.method ?? (options.body === undefined ? "GET" : "POST"),
      headers: {
        ...(options.body === undefined ? {} : { "Content-Type": "application/json" }),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...options.headers,
      },
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });
  } catch {
    throw new ApiError("Can't reach Tomato Live. Check your connection and try again.", "OFFLINE", 0);
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 401 && role) signOut(role);
    const error = body?.error;
    const field = error?.details?.fields?.[0];
    const message = field ? `${field.field}: ${field.issue}` : error?.message;
    throw new ApiError(message ?? "Something went wrong. Try again.", error?.code ?? "", response.status);
  }
  return body as T;
}

type Token = { access_token: string; expires_in: number; user: { role: Role } };

/** Saves the session under the account's real role, which it returns. */
export async function signIn(path: string, body: unknown): Promise<Role> {
  const reply = await api<Token>(null, path, { body });
  const saved: Saved = {
    token: reply.access_token,
    expires: Date.now() + reply.expires_in * 1000,
  };
  localStorage.setItem(keyOf(reply.user.role), JSON.stringify(saved));
  window.dispatchEvent(new Event("session"));
  return reply.user.role;
}

export function useSession(role: Role): string | null {
  const [token, setToken] = useState(() => tokenOf(role));
  useEffect(() => {
    const update = () => setToken(tokenOf(role));
    update();
    window.addEventListener("session", update);
    window.addEventListener("storage", update);
    return () => {
      window.removeEventListener("session", update);
      window.removeEventListener("storage", update);
    };
  }, [role]);
  return token;
}

/** Loads now and then every `ms`. A failed refresh keeps the last good data on screen. */
export function usePoll<T>(role: Role, path: string | null, ms = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef(0);
  const load = useCallback(async () => {
    if (!path) return;
    const mine = ++latest.current;
    try {
      const next = await api<T>(role, path);
      if (mine === latest.current) {
        setData(next);
        setError(null);
      }
    } catch (e) {
      if (mine === latest.current) setError((e as Error).message);
    }
  }, [role, path]);
  useEffect(() => {
    setData(null);
    void load();
    const timer = ms ? setInterval(load, ms) : undefined;
    return () => {
      latest.current++;
      clearInterval(timer);
    };
  }, [load, ms]);
  return { data, error, reload: load };
}

export type Tracking = {
  status: Status | null;
  rider: (Point & { stale: boolean }) | null;
  minutes: number | null;
  connected: boolean;
};

/** Follows an order's event stream, reconnecting until the order is finished. */
export function useTracking(role: Role, orderId: string): Tracking {
  const [state, setState] = useState<Tracking>({
    status: null,
    rider: null,
    minutes: null,
    connected: false,
  });
  useEffect(() => {
    const abort = new AbortController();
    let finished = false;
    const handle = (name: string, data: any) => {
      if (name === "snapshot" || name === "status")
        finished = data.status === "DELIVERED" || data.status === "CANCELLED";
      setState((old) => {
        const place = (p: any) => (p?.lat == null ? null : { lat: p.lat, lng: p.lng, stale: !!p.is_stale });
        switch (name) {
          case "snapshot":
            return {
              status: data.status,
              rider: place(data.rider_location),
              minutes: data.eta?.minutes ?? null,
              connected: true,
            };
          case "status":
            return { ...old, status: data.status, ...(finished ? { rider: null, minutes: null } : {}) };
          case "location":
            return { ...old, rider: place(data) };
          case "eta":
            return { ...old, minutes: data.minutes ?? null };
          case "location_stale":
            return { ...old, minutes: null, rider: old.rider && { ...old.rider, stale: true } };
          default:
            return old;
        }
      });
    };
    const run = async () => {
      while (!abort.signal.aborted && !finished) {
        try {
          const response = await fetch(`/api/orders/${orderId}/track`, {
            headers: { Authorization: `Bearer ${tokenOf(role)}` },
            signal: abort.signal,
          });
          if (response.status === 401) return signOut(role);
          if (response.status === 403 || response.status === 404) return;
          if (response.ok && response.body) {
            const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
            let buffer = "";
            for (;;) {
              const { value, done } = await reader.read();
              if (done) break;
              buffer += value;
              const blocks = buffer.split("\n\n");
              buffer = blocks.pop() ?? "";
              for (const block of blocks) {
                const name = /^event: (.*)$/m.exec(block)?.[1];
                const data = /^data: (.*)$/m.exec(block)?.[1];
                if (name && data) handle(name, JSON.parse(data));
              }
            }
          }
        } catch {
          /* dropped: fall through and reconnect */
        }
        if (abort.signal.aborted || finished) return;
        setState((old) => ({ ...old, connected: false }));
        await new Promise((resolve) => setTimeout(resolve, 2000));
      }
    };
    void run();
    return () => abort.abort();
  }, [role, orderId]);
  return state;
}
