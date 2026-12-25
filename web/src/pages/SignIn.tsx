import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import { Link } from "react-router";
import { api, CITY, type Demo, type Point, type Role, signIn, useSession } from "../api";
import { LiveMap } from "../LiveMap";
import { Logo, Problem } from "../ui";

export function Guard({ role, children }: { role: Role; children: ReactNode }) {
  return useSession(role) ? children : <SignIn role={role} />;
}

const TEXT: Record<Role, { title: string; home: string }> = {
  CUSTOMER: { title: "Order food", home: "/customer" },
  RESTAURANT: { title: "Run your kitchen", home: "/restaurant" },
  RIDER: { title: "Start riding", home: "/rider" },
  ADMIN: { title: "City operations", home: "/ops" },
};

function SignIn({ role }: { role: Role }) {
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [demo, setDemo] = useState<Demo | null>(null);
  const [place, setPlace] = useState<Point>(CITY);
  const [kitchen, setKitchen] = useState("");
  useEffect(() => {
    api<Demo>(null, "/demo").then(setDemo, () => setDemo(null));
  }, []);

  const attempt = async (path: string, body: unknown) => {
    setBusy(true);
    setError("");
    try {
      const actual = await signIn(path, body);
      if (actual !== role)
        setError(`That is a ${actual.toLowerCase()} account. It is signed in on its own page.`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const account = { email: form.get("email"), password: form.get("password") };
    if (!creating) return void attempt("/auth/login", account);
    const restaurant =
      role === "RESTAURANT"
        ? { restaurant: { name: form.get("name"), address: form.get("address"), ...place } }
        : {};
    void attempt("/auth/register", { ...account, role, ...restaurant });
  };

  return (
    <div className="signin">
      <Logo />
      <main>
        <h1>{TEXT[role].title}</h1>
        {demo && (
          <div className="demo-door">
            {role === "RESTAURANT" && (
              <label>
                Demo kitchen
                <select value={kitchen} onChange={(e) => setKitchen(e.target.value)}>
                  {demo.restaurants.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button
              className="primary"
              disabled={busy}
              onClick={() =>
                attempt("/demo/session", {
                  role,
                  ...(role === "RESTAURANT"
                    ? { restaurant_id: kitchen || demo.restaurants[0]?.id }
                    : {}),
                })
              }
            >
              Continue with a demo account
            </button>
          </div>
        )}
        <form onSubmit={submit}>
          <label>
            Email
            <input name="email" type="email" autoComplete="email" required />
          </label>
          <label>
            Password
            <input
              name="password"
              type="password"
              autoComplete={creating ? "new-password" : "current-password"}
              minLength={creating ? 8 : 1}
              required
            />
          </label>
          {creating && role === "RESTAURANT" && (
            <>
              <label>
                Restaurant name
                <input name="name" maxLength={200} required />
              </label>
              <label>
                Address
                <input name="address" maxLength={500} required />
              </label>
              <div className="picker">
                <LiveMap
                  label="Restaurant location"
                  pins={[{ id: "me", kind: "restaurant", ...place }]}
                  fitKey="once"
                  onPick={setPlace}
                />
                <small>Tap the map where riders should collect.</small>
              </div>
            </>
          )}
          <button className={demo ? "secondary" : "primary"} disabled={busy}>
            {creating ? "Create account" : "Sign in"}
          </button>
          <Problem>{error}</Problem>
        </form>
        {role !== "ADMIN" && (
          <button className="quiet" onClick={() => setCreating(!creating)}>
            {creating ? "I already have an account" : "Create an account"}
          </button>
        )}
        <Link to="/">Back to start</Link>
      </main>
    </div>
  );
}
