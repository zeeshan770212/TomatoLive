import { useCallback, useEffect, useRef, useState } from "react";

export type Role = "CUSTOMER" | "RESTAURANT" | "RIDER" | "ADMIN";
export type Status = "PLACED" | "ACCEPTED" | "READY" | "PICKED_UP" | "DELIVERED" | "CANCELLED";
export type StaffRole = "SUPPORT" | "OPERATIONS" | "SUPER_ADMIN";
export type Approval = "PENDING" | "APPROVED" | "REJECTED" | "SUSPENDED";
export type Point = { lat: number; lng: number };
export type Address = Point & { id: string; label: string; address: string };

export type Me = {
  id: string;
  role: Role;
  staff_role: StaffRole | null;
  name: string | null;
  email: string | null;
  phone: string | null;
  approval_status: Approval | null;
  review_note: string | null;
  restaurant_id: string | null;
  restaurant: ({ name: string; address: string } & Point) | null;
  rider_id: string | null;
  has_password: boolean;
  has_google: boolean;
};
export type Restaurant = {
  id: string;
  name: string;
  address: string;
  description: string | null;
  cuisines: string[];
  photo_url: string | null;
  is_open: boolean;
  is_accepting_orders: boolean;
  opens_at: string | null;
  closes_at: string | null;
  pure_veg: boolean;
  item_count: number;
  price_from: number | null;
  distance_m: number | null;
  delivery_fee: number | null;
  preparation_minutes: number;
  delivery_minutes: number | null;
  matching_dishes: string[];
} & Point;
export type FoodType = "VEG" | "EGG" | "NON_VEG";
export type OptionGroup = {
  name: string;
  min_choices: number;
  max_choices: number;
  /** For sizes: the chosen option's price is the price, not an extra. */
  sets_price: boolean;
  options: { id: string; name: string; price: number; is_available: boolean }[];
};
export type MenuItem = {
  id: string;
  name: string;
  description: string | null;
  category: string | null;
  food_type: FoodType | null;
  photo_url: string | null;
  price: number;
  is_available: boolean;
  option_groups: OptionGroup[];
};
export type Bill = {
  subtotal: number;
  delivery_fee: number;
  discount: number;
  tax: number;
  total: number;
  coupon_code: string | null;
};
export type Quote = Bill & { coupon_problem: string | null };
export type Order = Bill & {
  id: string;
  status: Status;
  payment_status: "PENDING" | "SUCCEEDED" | "FAILED" | "REFUNDED";
  restaurant_id: string;
  restaurant: { name: string; address: string; photo_url: string | null } & Point;
  rider_id: string | null;
  rider_name: string | null;
  customer_name: string | null;
  items: {
    menu_item_id: string | null;
    name: string;
    options: { id: string; name: string; price: number }[];
    quantity: number;
    subtotal: number;
  }[];
  delivery_address: ({ address: string | null } & Point) | null;
  customer_note: string | null;
  uses_codes: boolean;
  /** Only for the rider, until pickup. */
  pickup_code: string | null;
  /** Only for the customer, while the food is on its way. */
  delivery_code: string | null;
  cancellation_reason: string | null;
  cancelled_by: "CUSTOMER" | "RESTAURANT" | "ADMIN" | "SYSTEM" | null;
  created_at: string;
  accepted_at: string | null;
  ready_by: string | null;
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
  batched_with_order_id: string | null;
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
  batched_24h: number;
  surging: string[];
  average_delivery_minutes_24h: number | null;
  riders_online: number;
  riders: ({ id: string; active_orders: number; capacity: number } & Point)[];
  active_orders: Order[];
};

export const CITY: Point = { lat: 17.385, lng: 78.4867 };

/* One session per role, so all four apps can be open in one browser. The access token lives only
   in this page's memory. The browser keeps the refresh token in a cookie no script can read. */
export const PORTAL: Record<Role, string> = {
  CUSTOMER: "customer",
  RESTAURANT: "restaurant",
  RIDER: "rider",
  ADMIN: "staff",
};
type Token = { access_token: string; expires_in: number; user: { role: Role } };
const live: Partial<Record<Role, { token: string; expires: number }>> = {};
const pending: Partial<Record<Role, Promise<string | null>>> = {};
/** Roles whose session ended without the user asking for it. */
export const ended = new Set<Role>();
// Remembers only that there was a session, so signed-out visitors cause no failed request.
const mark = (role: Role) => `tomato-live:session:${role}`;
// Earlier versions kept tokens and an address here.
for (const old of [...Object.keys(PORTAL), "address"]) localStorage.removeItem(`tomato-live:${old}`);
// Google sent the browser back with a new session in the cookie; the first request picks it up.
if (location.hash === "#signed-in") {
  const door = location.pathname.split("/")[1];
  localStorage.setItem(mark(door === "restaurant" ? "RESTAURANT" : door === "rider" ? "RIDER" : "CUSTOMER"), "1");
  history.replaceState(history.state, "", location.pathname + location.search);
}
/** Whether any tab of this browser is signed in. */
export const signedInSomewhere = (role: Role) => localStorage.getItem(mark(role)) !== null;
const changed = () => window.dispatchEvent(new Event("session"));

export function adopt(reply: Token) {
  const role = reply.user.role;
  live[role] = { token: reply.access_token, expires: Date.now() + reply.expires_in * 1000 };
  localStorage.setItem(mark(role), "1");
  ended.delete(role);
  changed();
}

function forget(role: Role) {
  delete live[role];
  localStorage.removeItem(mark(role));
  changed();
}

// Signing out in one tab signs the others out.
window.addEventListener("storage", (e) => {
  for (const role of Object.keys(PORTAL) as Role[])
    if (e.key === mark(role) && e.newValue === null) forget(role);
});

/** A token that is good for a while yet, or null when signed out. Throws when offline. */
export function freshToken(role: Role): Promise<string | null> {
  const now = live[role];
  if (now && now.expires > Date.now() + 20_000) return Promise.resolve(now.token);
  if (!now && !localStorage.getItem(mark(role))) return Promise.resolve(null);
  return (pending[role] ??= api<Token>(null, "/auth/refresh", { body: { portal: PORTAL[role] } })
    .then(
      (reply) => {
        adopt(reply);
        return reply.access_token;
      },
      (e: ApiError) => {
        if (e.status !== 401) throw e;
        ended.add(role);
        forget(role);
        return null;
      },
    )
    .finally(() => delete pending[role]));
}

export async function signOut(role: Role) {
  await api(null, "/auth/logout", { body: { portal: PORTAL[role] } });
  forget(role);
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
  const photo = options.body instanceof Blob;
  const send = (token: string | null) =>
    fetch(`/api${path}`, {
      method: options.method ?? (options.body === undefined ? "GET" : "POST"),
      headers: {
        ...(options.body === undefined || photo ? {} : { "Content-Type": "application/json" }),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...options.headers,
      },
      body: photo ? (options.body as Blob) : options.body === undefined ? undefined : JSON.stringify(options.body),
    }).catch(() => {
      throw new ApiError("Can't reach Tomato Live. Check your connection and try again.", "OFFLINE", 0);
    });
  let response = await send(role && (await freshToken(role)));
  if (response.status === 401 && role && live[role]) {
    // Closed from elsewhere, or the clock is wrong: the refresh tells which.
    live[role].expires = 0;
    const token = await freshToken(role);
    response = await send(token); // without one, public pages still load
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const error = body?.error;
    const field = error?.details?.fields?.[0];
    const issue = field?.issue.replace(/^Value error, /, "");
    const message = field ? (field.field ? `${words(field.field)}: ${issue}` : issue) : error?.message;
    throw new ApiError(message ?? "Something went wrong. Try again.", error?.code ?? "", response.status);
  }
  return body as T;
}

export const words = (code: string) => code.toLowerCase().replaceAll("_", " ");

export async function signIn(path: string, body: unknown): Promise<void> {
  adopt(await api<Token>(null, path, { body }));
}

export type SessionState = "loading" | "in" | "out" | "offline";

export function useSession(role: Role): SessionState {
  const [state, setState] = useState<SessionState>(live[role] ? "in" : "loading");
  useEffect(() => {
    const update = () => {
      if (live[role]) return setState("in");
      freshToken(role).then((t) => setState(t ? "in" : "out"), () => setState("offline"));
    };
    update();
    window.addEventListener("session", update);
    window.addEventListener("online", update);
    return () => {
      window.removeEventListener("session", update);
      window.removeEventListener("online", update);
    };
  }, [role]);
  return state;
}

/** Shrinks a photo in the browser, so a phone does not upload 10 MB. The server checks it again. */
export async function uploadPhoto<T>(path: string, file: File): Promise<T> {
  let body: Blob = file;
  try {
    const picture = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, 1600 / Math.max(picture.width, picture.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(picture.width * scale);
    canvas.height = Math.round(picture.height * scale);
    const pen = canvas.getContext("2d")!;
    pen.fillStyle = "#fff";
    pen.fillRect(0, 0, canvas.width, canvas.height);
    pen.drawImage(picture, 0, 0, canvas.width, canvas.height);
    body = (await new Promise<Blob | null>((done) => canvas.toBlob(done, "image/jpeg", 0.88))) ?? file;
  } catch {
    /* not a picture this browser can read: let the server say so */
  }
  return api<T>("RESTAURANT", path, { method: "PUT", body });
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

type Page<T> = { has_more: boolean } & Record<string, T[]>;
export type Pages<T, P> = {
  items: T[];
  /** The first page's other fields; null until it has loaded. */
  first: P | null;
  error: string | null;
  more: (() => Promise<void>) | null;
  reload: () => Promise<void>;
};

/** A list in pages. Each refresh loads again as many as are on screen, so nothing goes stale.
    `all` keeps going to the end, for lists where a missing row would do harm. */
export function usePages<T extends { id: string }, P = unknown>(
  role: Role,
  path: string | null,
  field: string,
  { ms = 0, all = false, size = 30 } = {},
): Pages<T, P> {
  type State = { items: T[]; first: P | null; error: string | null; hasMore: boolean };
  const empty: State = { items: [], first: null, error: null, hasMore: false };
  const [state, setState] = useState(empty);
  const latest = useRef(0);
  const wanted = useRef(size);
  const load = useCallback(async () => {
    if (!path) return;
    const mine = ++latest.current;
    const found = new Map<string, T>();
    let first: P | null = null;
    let hasMore = true;
    let read = 0;
    try {
      while (hasMore && (all || read < wanted.current)) {
        const last = [...found.keys()].at(-1);
        // Orders continue after an order; everything else counts rows.
        const from = !read ? "" : field === "orders" ? `&after=${last}` : `&offset=${read}`;
        const page = await api<Page<T>>(role, `${path}${path.includes("?") ? "&" : "?"}limit=${all ? 100 : size}${from}`);
        if (mine !== latest.current) return;
        const rows = page[field] as T[];
        for (const row of rows) found.set(row.id, row);
        first ??= page as P;
        read += rows.length;
        hasMore = page.has_more && rows.length > 0;
      }
      setState({ items: [...found.values()], first, error: null, hasMore });
    } catch (e) {
      if (mine === latest.current) setState((old) => ({ ...old, error: (e as Error).message }));
    }
  }, [role, path, field, all, size]);
  useEffect(() => {
    wanted.current = size;
    setState(empty);
    void load();
    const timer = ms ? setInterval(load, ms) : undefined;
    return () => {
      latest.current++;
      clearInterval(timer);
    };
  }, [load, ms]);
  const more = async () => {
    wanted.current += size;
    await load();
  };
  return { items: state.items, first: state.first, error: state.error, more: state.hasMore ? more : null, reload: load };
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
          const token = await freshToken(role);
          if (!token) return;
          const response = await fetch(`/api/orders/${orderId}/track`, {
            headers: { Authorization: `Bearer ${token}` },
            signal: abort.signal,
          });
          if (response.status === 401 && live[role]) live[role].expires = 0;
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
