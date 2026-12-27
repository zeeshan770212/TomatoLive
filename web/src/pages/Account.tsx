import { useState } from "react";
import { api, type Me, type Role, signOut, usePoll } from "../api";
import { Action, Form } from "../ui";
import { PhoneField } from "./Doors";

type Device = { id: string; device: string | null; signed_in_at: string; last_used_at: string; current: boolean };

/** "Chrome on Mac", from a browser's long description of itself. */
function deviceName(agent: string | null) {
  if (!agent) return "Unknown device";
  const find = (list: [RegExp, string][]) => list.find(([pattern]) => pattern.test(agent))?.[1];
  const app = find([
    [/Edg\//, "Edge"],
    [/OPR\//, "Opera"],
    [/Firefox\/|FxiOS/, "Firefox"],
    [/Chrome\/|CriOS/, "Chrome"],
    [/Safari\//, "Safari"],
  ]);
  const system = find([
    [/iPhone/, "iPhone"],
    [/iPad/, "iPad"],
    [/Android/, "Android"],
    [/Mac OS X/, "Mac"],
    [/Windows/, "Windows"],
    [/Linux/, "Linux"],
  ]);
  return app && system ? `${app} on ${system}` : (app ?? system ?? agent.slice(0, 40));
}

const when = (iso: string) =>
  new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

export function Account({ role, onSaved, children }: { role: Role; onSaved?: () => void; children?: React.ReactNode }) {
  const me = usePoll<Me>(role, "/auth/me");
  const devices = usePoll<{ sessions: Device[] }>(role, "/auth/sessions");
  const [saved, setSaved] = useState("");
  const list = devices.data?.sessions ?? [];
  return (
    <main className="desk account">
      <h1>Your account</h1>
      {me.data && (
        <section>
          <h2>Profile</h2>
          <p>
            {me.data.email}
            {me.data.staff_role && `, ${me.data.staff_role.toLowerCase().replace("_", " ")}`}
          </p>
          {me.data.has_google && <p>You can sign in with Google.</p>}
          <Form
            submit="Save"
            run={async (v) => {
              await api(role, "/auth/me", { method: "PATCH", body: { name: v.name, phone: v.phone || undefined } });
              setSaved("profile");
              onSaved?.();
            }}
          >
            <label>
              Name
              <input name="name" autoComplete="name" defaultValue={me.data.name ?? ""} maxLength={120} required />
            </label>
            <PhoneField value={me.data.phone} optional={role === "CUSTOMER"} />
          </Form>
          {saved === "profile" && <p role="status">Saved.</p>}
        </section>
      )}
      {children}
      {me.data && role !== "CUSTOMER" && !me.data.has_password && (
        <section>
          <h2>Password</h2>
          <p>You sign in with Google, so you don't need one. To add one, sign out and choose "Forgot password".</p>
        </section>
      )}
      {role !== "CUSTOMER" && me.data?.has_password && (
        <section>
          <h2>Password</h2>
          <Form
            submit="Change password"
            run={async (v, form) => {
              await api(role, "/auth/change-password", { body: v });
              form.reset();
              setSaved("password");
              await devices.reload();
            }}
          >
            <label>
              Current password
              <input name="current_password" type="password" autoComplete="current-password" required />
            </label>
            <label>
              New password
              <input name="new_password" type="password" autoComplete="new-password" minLength={10} maxLength={128} required />
              <small>At least 10 characters. Your other devices will be signed out.</small>
            </label>
          </Form>
          {saved === "password" && <p role="status">Password changed.</p>}
        </section>
      )}
      <section>
        <h2>Signed-in devices</h2>
        <ul className="devices">
          {list.map((d) => (
            <li key={d.id}>
              <span>
                <strong>{deviceName(d.device)}</strong>
                <small>{d.current ? "This device" : `Last used ${when(d.last_used_at)}`}</small>
              </span>
              {!d.current && (
                <Action
                  className="secondary"
                  run={async () => {
                    await api(role, `/auth/sessions/${d.id}`, { method: "DELETE" });
                    await devices.reload();
                  }}
                >
                  Sign out
                </Action>
              )}
            </li>
          ))}
        </ul>
        <div className="row">
          <Action className="secondary" run={() => signOut(role)}>
            Sign out here
          </Action>
          {list.length > 1 && (
            <Action
              className="quiet danger"
              run={async () => {
                await api(role, "/auth/sessions/close-others", { method: "POST" });
                await devices.reload();
              }}
            >
              Sign out all other devices
            </Action>
          )}
        </div>
      </section>
    </main>
  );
}
