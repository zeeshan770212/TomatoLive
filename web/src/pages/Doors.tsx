import qrcode from "qrcode-generator";
import { type ReactNode, useMemo, useState } from "react";
import { Link, Navigate, useLocation, useSearchParams } from "react-router";
import { api, ended, PORTAL, type Role, signIn, useSession } from "../api";
import { Table } from "../art";
import { Form, Icon, type IconName, Logo, useTitle } from "../ui";

const SELL: Record<Exclude<Role, "CUSTOMER">, { title: string; points: [IconName, string][] }> = {
  RESTAURANT: {
    title: "More orders for your kitchen",
    points: [
      ["menu", "Your menu, photos, prices and hours, changed by you at any time"],
      ["receipt", "Paid orders arrive as tickets, ready to cook"],
      ["bike", "The nearest rider collects each order when the food is ready"],
    ],
  },
  RIDER: {
    title: "Ride when it suits you",
    points: [
      ["pin", "Orders near you, one tap to accept"],
      ["map", "The route to the restaurant and to the door"],
      ["check", "Go online and offline whenever you like"],
    ],
  },
  ADMIN: {
    title: "The whole city on one screen",
    points: [
      ["map", "Every rider and order, live"],
      ["shield", "Approvals for restaurants and riders"],
      ["people", "Customer accounts and the team"],
    ],
  },
};

/** Shows the app to someone signed in for this role, and that role's own door to everyone else. */
export function Guard({ role, children }: { role: Exclude<Role, "CUSTOMER">; children: ReactNode }) {
  const state = useSession(role);
  if (state === "in") return children;
  if (state === "loading") return <div className="door" aria-busy="true" />;
  const sell = SELL[role];
  return (
    <div className="door">
      <aside>
        <Logo />
        <h2>{sell.title}</h2>
        <ul>
          {sell.points.map(([icon, text]) => (
            <li key={text}>
              <Icon name={icon} /> {text}
            </li>
          ))}
        </ul>
        <Table />
      </aside>
      <main>
        {state === "offline" ? (
          <Offline />
        ) : (
          <>
            {ended.has(role) && (
              <p className="notice">
                {role === "RIDER"
                  ? "You were signed out. That happens when you sign in on another phone."
                  : "Your session has ended. Sign in again."}
              </p>
            )}
            {role === "ADMIN" ? <StaffDoor /> : <PartnerDoor role={role} />}
            <Link to="/">Order food instead</Link>
          </>
        )}
      </main>
    </div>
  );
}

function Offline() {
  return (
    <>
      <h1>Can't reach Tomato Live</h1>
      <p>Check your connection. This page carries on by itself once you are back online.</p>
      <button className="secondary" onClick={() => location.reload()}>
        Try again
      </button>
    </>
  );
}

/** Pages of the customer site that belong to an account. */
export function Members({ children }: { children: ReactNode }) {
  const state = useSession("CUSTOMER");
  const { pathname } = useLocation();
  if (state === "in") return children;
  if (state === "loading") return <main className="band results" aria-busy="true" />;
  if (state === "offline")
    return (
      <main className="band signin">
        <Offline />
      </main>
    );
  return <Navigate to={`/login?next=${encodeURIComponent(pathname)}`} replace />;
}

export function Login() {
  const state = useSession("CUSTOMER");
  const [params] = useSearchParams();
  useTitle("Sign in");
  const next = params.get("next") ?? "/";
  // Only ever a page of this site, whatever the link said.
  if (state === "in") return <Navigate to={/^\/(?![/\\])/.test(next) ? next : "/"} replace />;
  return (
    <main className="band signin">
      {state === "offline" ? (
        <Offline />
      ) : (
        <>
          {ended.has("CUSTOMER") && <p className="notice">Your session has ended. Sign in again.</p>}
          <CustomerDoor />
        </>
      )}
    </main>
  );
}

type Sent = { request_id: string };

function CodeField() {
  return (
    <label>
      6-digit code
      <input
        name="code"
        className="code"
        inputMode="numeric"
        autoComplete="one-time-code"
        pattern="[0-9]{6}"
        maxLength={6}
        required
        autoFocus
      />
    </label>
  );
}

function EmailField() {
  return (
    <label>
      Email
      <input name="email" type="email" autoComplete="email" required />
    </label>
  );
}

function PasswordField({ fresh, name = "password", label }: { fresh?: boolean; name?: string; label?: string }) {
  return (
    <label>
      {label ?? (fresh ? "New password" : "Password")}
      <input
        name={name}
        type="password"
        autoComplete={fresh ? "new-password" : "current-password"}
        minLength={fresh ? 10 : 1}
        maxLength={128}
        required
      />
      {fresh && <small>At least 10 characters</small>}
    </label>
  );
}

function CustomerDoor() {
  const [sent, setSent] = useState<{ email: string; id: string } | null>(null);
  if (sent)
    return (
      <>
        <h1>Check your email</h1>
        <p>We sent a code to {sent.email}. It works for 10 minutes.</p>
        <Form submit="Continue" run={(v) => signIn("/auth/customer/verify", { request_id: sent.id, code: v.code })}>
          <CodeField />
        </Form>
        <button className="link" onClick={() => setSent(null)}>
          Send a new code or change the email
        </button>
      </>
    );
  return (
    <>
      <h1>Sign in or create an account</h1>
      <p>Enter your email and we'll send you a code. There's no password to remember.</p>
      <Form
        submit="Email me a code"
        run={async (v) => {
          const reply = await api<Sent>(null, "/auth/customer/code", { body: { email: v.email } });
          setSent({ email: v.email!, id: reply.request_id });
        }}
      >
        <EmailField />
      </Form>
    </>
  );
}

const PARTNER = {
  RESTAURANT: {
    title: "Run your kitchen",
    join: "Sell on Tomato Live",
    steps: ["Confirm your email", "Tell us about the restaurant and its food licence", "Prepare your menu while we check"],
    person: "Owner's name",
  },
  RIDER: {
    title: "Ready to ride?",
    join: "Ride with Tomato Live",
    steps: ["Confirm your email", "Tell us about your vehicle", "Go online once we've checked your papers"],
    person: "Your name",
  },
};

function PartnerDoor({ role }: { role: "RESTAURANT" | "RIDER" }) {
  const [step, setStep] = useState<"login" | "join" | "confirm" | "forgot">("login");
  const [sent, setSent] = useState("");
  const door = PORTAL[role];
  const text = PARTNER[role];
  if (step === "forgot") return <ResetPassword door={door} onDone={() => setStep("login")} />;
  if (step === "confirm")
    return (
      <>
        <h1>Confirm your email</h1>
        <p>We sent you a code. It works for 10 minutes.</p>
        <Form submit="Confirm" run={(v) => signIn(`/auth/${door}/confirm`, { request_id: sent, code: v.code })}>
          <CodeField />
        </Form>
        <button className="link" onClick={() => setStep("join")}>
          Start again with another email
        </button>
      </>
    );
  if (step === "join")
    return (
      <>
        <h1>{text.join}</h1>
        <ol className="how">
          {text.steps.map((s) => (
            <li key={s}>{s}</li>
          ))}
        </ol>
        <Form
          submit="Create account"
          run={async (v) => {
            const reply = await api<Sent>(null, `/auth/${door}/register`, { body: v });
            setSent(reply.request_id);
            setStep("confirm");
          }}
        >
          <label>
            {text.person}
            <input name="name" autoComplete="name" maxLength={120} required />
          </label>
          <PhoneField />
          <EmailField />
          <PasswordField fresh label="Password" />
        </Form>
        <button className="link" onClick={() => setStep("login")}>
          I already have an account
        </button>
      </>
    );
  return (
    <>
      <h1>{text.title}</h1>
      <Form submit="Sign in" run={(v) => signIn(`/auth/${door}/login`, v)}>
        <EmailField />
        <PasswordField />
      </Form>
      <div className="row">
        <button className="link" onClick={() => setStep("forgot")}>
          Forgot password
        </button>
        <button className="link" onClick={() => setStep("join")}>
          {text.join}
        </button>
      </div>
    </>
  );
}

export function PhoneField({ value }: { value?: string | null }) {
  return (
    <label>
      Mobile number
      <input
        name="phone"
        type="tel"
        autoComplete="tel-national"
        placeholder="98765 43210"
        defaultValue={value?.replace("+91", "") ?? undefined}
        maxLength={20}
        required
      />
    </label>
  );
}

type TwoStep = { two_step_token: string; setup_key: string | null; setup_link: string | null };

function StaffDoor() {
  const [next, setNext] = useState<TwoStep | null>(null);
  const [forgot, setForgot] = useState(false);
  if (forgot) return <ResetPassword door="staff" onDone={() => setForgot(false)} />;
  if (next)
    return (
      <>
        <h1>{next.setup_link ? "Link your authenticator app" : "Enter your code"}</h1>
        {next.setup_link ? (
          <>
            <p>Scan this with an authenticator app, then enter the code it shows. You only do this once.</p>
            <QrCode text={next.setup_link} />
            <p>
              Can't scan it? Type this key into the app: <code>{next.setup_key!.replace(/(.{4})/g, "$1 ")}</code>
            </p>
          </>
        ) : (
          <p>Open your authenticator app and enter the code for Tomato Live.</p>
        )}
        <Form
          submit="Sign in"
          run={(v) => signIn("/auth/staff/two-step", { two_step_token: next.two_step_token, code: v.code })}
        >
          <CodeField />
        </Form>
        <button className="link" onClick={() => setNext(null)}>
          Start again
        </button>
      </>
    );
  return (
    <>
      <h1>City operations</h1>
      <p>For Tomato Live staff. A super admin has to invite you.</p>
      <Form
        submit="Continue"
        run={async (v) => setNext(await api<TwoStep>(null, "/auth/staff/login", { body: v }))}
      >
        <EmailField />
        <PasswordField />
      </Form>
      <button className="link" onClick={() => setForgot(true)}>
        Set or reset password
      </button>
    </>
  );
}

function QrCode({ text }: { text: string }) {
  const { path, size } = useMemo(() => {
    const qr = qrcode(0, "M");
    qr.addData(text);
    qr.make();
    const size = qr.getModuleCount();
    let path = "";
    for (let y = 0; y < size; y++)
      for (let x = 0; x < size; x++) if (qr.isDark(y, x)) path += `M${x} ${y}h1v1h-1z`;
    return { path, size };
  }, [text]);
  return (
    <svg className="qr" viewBox={`-4 -4 ${size + 8} ${size + 8}`} role="img" aria-label="Setup code for your authenticator app">
      <rect x="-4" y="-4" width={size + 8} height={size + 8} fill="#fff" />
      <path d={path} shapeRendering="crispEdges" />
    </svg>
  );
}

function ResetPassword({ door, onDone }: { door: string; onDone: () => void }) {
  const [sent, setSent] = useState("");
  const [done, setDone] = useState(false);
  if (done)
    return (
      <>
        <h1>Password changed</h1>
        <p>Every device was signed out. Sign in with your new password.</p>
        <button className="primary" onClick={onDone}>
          Sign in
        </button>
      </>
    );
  return (
    <>
      <h1>Choose a new password</h1>
      {sent ? (
        <>
          <p>If that account exists, a code is on its way. It works for 10 minutes.</p>
          <Form
            submit="Change password"
            run={async (v) => {
              await api(null, `/auth/${door}/reset-password`, { body: { request_id: sent, ...v } });
              setDone(true);
            }}
          >
            <CodeField />
            <PasswordField fresh />
          </Form>
        </>
      ) : (
        <Form
          submit="Email me a code"
          run={async (v) => {
            const reply = await api<Sent>(null, `/auth/${door}/forgot-password`, { body: v });
            setSent(reply.request_id);
          }}
        >
          <EmailField />
        </Form>
      )}
      <button className="link" onClick={onDone}>
        Back to sign in
      </button>
    </>
  );
}
