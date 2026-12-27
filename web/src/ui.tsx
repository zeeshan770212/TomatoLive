import { Component, type ReactNode, useEffect, useRef, useState } from "react";
import { Link, NavLink } from "react-router";
import type { Bill, FoodType, MenuItem, Point, Status } from "./api";

export const rupees = (n: number) =>
  `₹${n.toLocaleString("en-IN", { minimumFractionDigits: n % 1 ? 2 : 0, maximumFractionDigits: 2 })}`;
export const shortId = (id: string) => id.slice(0, 4).toUpperCase();
export const clock = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
export const dayAndTime = (iso: string) =>
  new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
export const km = (m: number) => (m < 950 ? `${Math.round(m / 10) * 10} m` : `${(m / 1000).toFixed(1)} km`);
export const at = (p: Point): Point => ({ lat: p.lat, lng: p.lng });
export const metres = (a: Point, b: Point) => {
  const x = (b.lng - a.lng) * 111320 * Math.cos((a.lat * Math.PI) / 180);
  return Math.hypot(x, (b.lat - a.lat) * 111320);
};
/** "21:30:00", the city's time, as people say it. */
export const hour = (time: string) => {
  const [h = 0, m = 0] = time.split(":").map(Number);
  return `${h % 12 || 12}${m ? `:${String(m).padStart(2, "0")}` : ""} ${h < 12 ? "am" : "pm"}`;
};

/** A menu by section, with dishes that have none last. */
export function bySection(items: MenuItem[]): [string, MenuItem[]][] {
  const groups: Record<string, MenuItem[]> = {};
  for (const i of items) (groups[i.category ?? ""] ??= []).push(i);
  return Object.entries(groups).sort(([a], [b]) => (a ? (b ? a.localeCompare(b) : -1) : 1));
}

export const LABEL: Record<Status, string> = {
  PLACED: "Placed",
  ACCEPTED: "Cooking",
  READY: "Ready",
  PICKED_UP: "On the way",
  DELIVERED: "Delivered",
  CANCELLED: "Cancelled",
};

const ICONS = {
  pin: "M12 21s7-6.3 7-11.5a7 7 0 1 0-14 0C5 14.7 12 21 12 21Zm0-9a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z",
  search: "m20 20-4.5-4.5M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 0 1 13 0Z",
  bag: "M5 8h14l-1 12H6L5 8Zm4 0V7a3 3 0 0 1 6 0v1",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm-7.5 8c1-4 4-5.5 7.5-5.500s6.5 1.5 7.5 5.5",
  receipt: "M6 3h12v18l-3-2-3 2-3-2-3 2V3Zm3 5h6M9 12h6",
  menu: "M7 4v6a2.5 2.5 0 0 0 5 0V4M9.5 4v16M17.5 20V4c-3 2-3 8 0 9",
  history: "M4 12a8 8 0 1 0 2.5-5.800L4 8.500M4 4v4.500h4.500M12 8v4.500l3 2",
  store: "M4 10v10h16V10M3 10l2-6h14l2 6a3 3 0 0 1-6 0 3 3 0 0 1-6 0 3 3 0 0 1-6 0Zm6 10v-5h6v5",
  bike: "M9 17a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm12 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM6 17h5.500l3.5-7h-4.500M15 10l3 7M13.5 6H17",
  map: "m9 5-6 2v12l6-2 6 2 6-2V5l-6 2-6-2Zm0 0v12m6-10v12",
  check: "m5 12.5 4.5 4.500L19 7.5",
  people: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Zm-6 9c.8-3.5 3-5 6-5s5.2 1.5 6 5M16 4.500a3.5 3.5 0 0 1 0 6.300M18 15.500c1.6.8 2.5 2.3 3 4.5",
  refund: "M4 5v5h5M4.600 10A8 8 0 1 1 4 13",
  shield: "M12 3 5 6v5.500c0 4.5 3 7.8 7 9.5 4-1.7 7-5 7-9.500V6l-7-3Zm-3 9 2.2 2.200L15.5 10",
  list: "M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01",
  down: "m6 9.5 6 6 6-6",
  camera: "M4 8h3.500L9 5.500h6L16.5 8H20v11H4V8Zm8 8.500a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z",
  tag: "M4 4h8l8 8-8 8-8-8V4Zm4.500 4.500h.01",
  close: "m6 6 12 12M18 6 6 18",
  phone: "M6.500 4h3l1.500 4-2 1.500a11 11 0 0 0 5.500 5.500l1.500-2 4 1.500v3a2 2 0 0 1-2 2A15.500 15.500 0 0 1 4.500 6a2 2 0 0 1 2-2Z",
  chat: "M4 5h16v11H10l-4 4v-4H4V5Zm4 4h8M8 12h5",
};
export type IconName = keyof typeof ICONS;

export function Icon({ name, size = 22 }: { name: IconName; size?: number }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" width={size} height={size} aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

export function Logo({ to = "/", note }: { to?: string; note?: string }) {
  return (
    <Link to={to} className="logo" aria-label="Tomato Live home">
      <img src="/favicon.svg" alt="" width="30" height="30" />
      <span>
        Tomato Live
        {note && <small>{note}</small>}
      </span>
    </Link>
  );
}

const FOOD: Record<FoodType, string> = { VEG: "Vegetarian", EGG: "Contains egg", NON_VEG: "Non-vegetarian" };
export function FoodMark({ type }: { type: FoodType | null }) {
  return type && <span className={`mark ${type}`} role="img" aria-label={FOOD[type]} title={FOOD[type]} />;
}

/** The side menu of the restaurant, rider, and staff apps; a tab bar at the bottom on phones. */
export function Shell({
  home,
  note,
  links,
  head,
  children,
}: {
  home: string;
  note: string;
  links: { to: string; label: string; icon: IconName; count?: number }[];
  head?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="shell">
      <aside>
        <Logo to={home} note={note} />
        <nav aria-label="Main">
          {links.map((l) => (
            <NavLink key={l.to} to={l.to} end={l.to === home}>
              <Icon name={l.icon} />
              <span>{l.label}</span>
              {!!l.count && <b>{l.count}</b>}
            </NavLink>
          ))}
        </nav>
      </aside>
      <div className="work">
        {head && <header className="head">{head}</header>}
        {children}
      </div>
    </div>
  );
}

/** A form that waits for its action and shows why it failed. Values arrive trimmed. */
export function Form({
  run,
  submit,
  children,
  className,
}: {
  run: (values: Record<string, string>, form: HTMLFormElement) => Promise<unknown>;
  submit: string;
  children: ReactNode;
  className?: string;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <form
      className={className}
      onSubmit={async (e) => {
        e.preventDefault();
        e.stopPropagation();
        const form = e.currentTarget;
        const values: Record<string, string> = {};
        new FormData(form).forEach((value, key) => {
          values[key] = key.includes("password") ? String(value) : String(value).trim();
        });
        setBusy(true);
        setError("");
        try {
          await run(values, form);
        } catch (e) {
          setError((e as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      {children}
      <button className="primary" disabled={busy} aria-busy={busy}>
        {submit}
      </button>
      <Problem>{error}</Problem>
    </form>
  );
}

/** What was ordered, with its choices, as one line of text. */
export const dishText = (i: { quantity: number; name: string; options: { name: string }[] }) =>
  `${i.quantity} × ${i.name}${i.options.length ? ` (${i.options.map((o) => o.name).join(", ")})` : ""}`;

export function BillRows({ bill, label }: { bill: Bill; label: string }) {
  return (
    <dl className="bill">
      <dt>Food</dt>
      <dd>{rupees(bill.subtotal)}</dd>
      <dt>Delivery fee</dt>
      <dd>{bill.delivery_fee ? rupees(bill.delivery_fee) : "Free"}</dd>
      {bill.discount > 0 && (
        <>
          <dt>Coupon {bill.coupon_code}</dt>
          <dd className="open">−{rupees(bill.discount)}</dd>
        </>
      )}
      {bill.tax > 0 && (
        <>
          <dt>GST</dt>
          <dd>{rupees(bill.tax)}</dd>
        </>
      )}
      <dt>{label}</dt>
      <dd>{rupees(bill.total)}</dd>
    </dl>
  );
}

export function Pill({ status }: { status: Status }) {
  return <span className={`pill ${status}`}>{LABEL[status]}</span>;
}

export function Problem({ children }: { children: ReactNode }) {
  return children ? (
    <p className="problem" role="alert">
      {children}
    </p>
  ) : null;
}

/** A button that waits for its action and shows why it failed. */
export function Action({
  run,
  children,
  className = "primary",
  disabled,
}: {
  run: () => Promise<unknown>;
  children: ReactNode;
  className?: string;
  disabled?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <>
      <button
        type="button"
        className={className}
        disabled={busy || disabled}
        aria-busy={busy}
        onClick={async () => {
          setBusy(true);
          setError("");
          try {
            await run();
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        {children}
      </button>
      <Problem>{error}</Problem>
    </>
  );
}

export function More({ list }: { list: { more: (() => Promise<void>) | null } }) {
  return list.more ? (
    <div className="more">
      <Action className="secondary" run={list.more}>
        Show more
      </Action>
    </div>
  ) : null;
}

export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (!dialog.current?.open) dialog.current?.showModal();
  }, []);
  return (
    <dialog ref={dialog} onClose={onClose} aria-label={title} onClick={(e) => e.target === dialog.current && onClose()}>
      <div>
        <header>
          <h2>{title}</h2>
          <button type="button" className="quiet" aria-label="Close" onClick={onClose}>
            <Icon name="close" />
          </button>
        </header>
        {children}
      </div>
    </dialog>
  );
}

export function Stepper({ name, count, change }: { name: string; count: number; change: (to: number) => void }) {
  if (!count)
    return (
      <button type="button" className="add" onClick={() => change(1)} aria-label={`Add ${name}`}>
        Add
      </button>
    );
  return (
    <div className="stepper">
      <button type="button" onClick={() => change(count - 1)} aria-label={`One less ${name}`}>
        −
      </button>
      <output>{count}</output>
      <button type="button" onClick={() => change(Math.min(20, count + 1))} aria-label={`One more ${name}`}>
        +
      </button>
    </div>
  );
}

/** One broken page must not leave a blank screen. */
export class Safely extends Component<{ children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  override render() {
    if (!this.state.failed) return this.props.children;
    return (
      <main className="band signin">
        <Logo />
        <h1>Something broke on this page</h1>
        <p>Your basket and orders are safe. Reload to carry on.</p>
        <button className="primary" onClick={() => location.reload()}>
          Reload
        </button>
      </main>
    );
  }
}

/** Rerenders every second and returns the time. */
export function useNow() {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

export function useTitle(title: string) {
  useEffect(() => void (document.title = `${title} | Tomato Live`), [title]);
}

export function since(iso: string, now: number) {
  const seconds = Math.max(0, Math.floor((now - Date.parse(iso)) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** Four digits that the other person reads out. */
export function CodeForm({ label, submit, run }: { label: string; submit: string; run: (code: string) => Promise<void> }) {
  return (
    <Form className="code-form" submit={submit} run={({ code }) => run(code ?? "")}>
      <label>
        {label}
        <input name="code" inputMode="numeric" autoComplete="off" pattern="[0-9]{4}" maxLength={4} title="4 digits" required />
      </label>
    </Form>
  );
}
