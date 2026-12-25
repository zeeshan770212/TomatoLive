import { type ReactNode, useEffect, useState } from "react";
import { Link, NavLink } from "react-router";
import type { Role, Status } from "./api";

export const rupees = (n: number) =>
  `₹${n.toLocaleString("en-IN", { minimumFractionDigits: n % 1 ? 2 : 0, maximumFractionDigits: 2 })}`;
export const shortId = (id: string) => id.slice(0, 4).toUpperCase();
export const clock = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
export const km = (m: number) => (m < 950 ? `${Math.round(m / 10) * 10} m` : `${(m / 1000).toFixed(1)} km`);

export const LABEL: Record<Status, string> = {
  PLACED: "Placed",
  ACCEPTED: "Cooking",
  READY: "Ready",
  PICKED_UP: "On the way",
  DELIVERED: "Delivered",
  CANCELLED: "Cancelled",
};

export function Logo() {
  return (
    <Link to="/" className="logo" aria-label="Tomato Live home">
      <img src="/favicon.svg" alt="" width="28" height="28" />
      Tomato Live
    </Link>
  );
}

export const HOME: Record<Role, string> = {
  CUSTOMER: "/customer",
  RESTAURANT: "/restaurant",
  RIDER: "/rider",
  ADMIN: "/ops",
};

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

export function Bar({ role, children }: { role: Role; children?: ReactNode }) {
  return (
    <header className="bar">
      <Logo />
      <nav>{children}</nav>
      <NavLink className="quiet" to={`${HOME[role]}/account`}>
        Account
      </NavLink>
    </header>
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

/** Rerenders every second and returns the time. */
export function useNow() {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

export function since(iso: string, now: number) {
  const seconds = Math.max(0, Math.floor((now - Date.parse(iso)) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

const COLOURS = ["#d63420", "#1d6b45", "#e9a820", "#6b2d4e", "#2b5f82"];
const seedOf = (text: string) =>
  [...text].reduce((h, c) => Math.imul(h ^ c.charCodeAt(0), 16777619) >>> 0, 2166136261);

/** A plate of food drawn from the dish's name, so every dish looks different and stays the same. */
export function Plate({ name, size = 72 }: { name: string; size?: number }) {
  let seed = seedOf(name);
  const next = () => (seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff;
  const main = COLOURS[Math.floor(next() * COLOURS.length)]!;
  const bits = Array.from({ length: 9 }, (_, i) => {
    const angle = next() * Math.PI * 2;
    const away = 4 + next() * 15;
    return (
      <ellipse
        key={i}
        cx={40 + Math.cos(angle) * away}
        cy={40 + Math.sin(angle) * away}
        rx={3 + next() * 5}
        ry={2 + next() * 3}
        transform={`rotate(${next() * 180} 40 40)`}
        fill={COLOURS[Math.floor(next() * COLOURS.length)]}
      />
    );
  });
  return (
    <svg className="plate" viewBox="0 0 80 80" width={size} height={size} aria-hidden="true">
      <circle cx="40" cy="40" r="39" fill="#fff" stroke="#d3dbd2" />
      <circle cx="40" cy="40" r="28" fill="#f1f4ef" />
      <circle cx="40" cy="40" r="24" fill={main} opacity=".22" />
      {bits}
    </svg>
  );
}

export const colourOf = (name: string) => COLOURS[(seedOf(name) >>> 9) % COLOURS.length]!;
