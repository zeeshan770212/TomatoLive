import { useState } from "react";
import { api, usePages } from "../api";
import { Action, dayAndTime, Form, More, Problem, rupees } from "../ui";

type Coupon = {
  id: string;
  code: string;
  title: string;
  condition: string | null;
  note: string | null;
  is_active: boolean;
  is_listed: boolean;
  starts_at: string;
  ends_at: string | null;
  max_uses: number | null;
  uses: number;
  discounts: number;
};
const KINDS = { PERCENT: "Percent off the food", FLAT: "Rupees off the food", FREE_DELIVERY: "Free delivery" };
const today = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });

function state(c: Coupon) {
  if (!c.is_active) return "Stopped";
  if (c.ends_at && Date.parse(c.ends_at) <= Date.now()) return "Ended";
  if (Date.parse(c.starts_at) > Date.now()) return `Starts ${dayAndTime(c.starts_at)}`;
  if (c.max_uses !== null && c.uses >= c.max_uses) return "Fully used";
  return c.ends_at ? `Until ${dayAndTime(c.ends_at)}` : "Running";
}

export function Coupons({ acts }: { acts: boolean }) {
  const pages = usePages<Coupon>("ADMIN", "/staff/coupons", "coupons", { ms: 15_000 });
  const { error, reload } = pages;
  const [kind, setKind] = useState<keyof typeof KINDS>("PERCENT");
  return (
    <main className="desk">
      <h1>Coupons</h1>
      <Problem>{error}</Problem>
      {pages.first !== null && !pages.items.length && <p>No coupons yet.</p>}
      <ul className="devices">
        {pages.items.map((c) => (
          <li key={c.id}>
            <span>
              <strong>{c.code}</strong> {c.title}
              <small>
                {[
                  state(c),
                  c.condition,
                  c.is_listed ? null : "Hidden, works by typing the code",
                  `${c.max_uses === null ? c.uses : `${c.uses} of ${c.max_uses}`} used, ${rupees(c.discounts)} given`,
                  c.note,
                ]
                  .filter(Boolean)
                  .join(". ")}
              </small>
            </span>
            {acts && (
              <Action
                className="secondary"
                run={async () => {
                  await api("ADMIN", `/staff/coupons/${c.id}`, { method: "PATCH", body: { is_active: !c.is_active } });
                  await reload();
                }}
              >
                {c.is_active ? "Stop" : "Restart"}
              </Action>
            )}
          </li>
        ))}
      </ul>
      <More list={pages} />
      {acts && (
        <section>
          <h2>Create a coupon</h2>
          <p className="soft">Its terms can't be changed later. You can stop it at any time.</p>
          <Form
            submit="Create coupon"
            run={async (v, form) => {
              const number = (text?: string) => (text ? Number(text) : undefined);
              await api("ADMIN", "/staff/coupons", {
                body: {
                  code: v.code,
                  kind,
                  value: number(v.value) ?? 0,
                  max_discount: number(v.max_discount),
                  min_order: number(v.min_order) ?? 0,
                  starts_at: v.starts && v.starts > today() ? `${v.starts}T00:00:00+05:30` : undefined,
                  ends_at: v.ends ? `${v.ends}T23:59:59+05:30` : undefined,
                  max_uses: number(v.max_uses),
                  max_uses_per_customer: v.each ? Number(v.each) : null,
                  first_order_only: "first" in v,
                  is_listed: "listed" in v,
                  note: v.note || undefined,
                },
              });
              form.reset();
              setKind("PERCENT");
              await reload();
            }}
          >
            <div className="row">
              <label>
                Code
                <input name="code" required minLength={3} maxLength={20} pattern="[A-Za-z0-9]+" title="Letters and numbers only" autoCapitalize="characters" />
              </label>
              <label>
                What it gives
                <select value={kind} onChange={(e) => setKind(e.target.value as keyof typeof KINDS)}>
                  {Object.entries(KINDS).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="row">
              {kind === "PERCENT" && (
                <>
                  <label>
                    Percent off
                    <input name="value" type="number" min={1} max={90} step={1} required />
                  </label>
                  <label>
                    Most it can take off, in rupees
                    <input name="max_discount" type="number" min={1} step="0.01" placeholder="No limit" />
                  </label>
                </>
              )}
              {kind === "FLAT" && (
                <label>
                  Rupees off
                  <input name="value" type="number" min={1} max={100000} step="0.01" required />
                </label>
              )}
              <label>
                Smallest food order, in rupees
                <input name="min_order" type="number" min={0} step="0.01" placeholder="Any" />
              </label>
            </div>
            <div className="row">
              <label>
                First day
                <input name="starts" type="date" min={today()} defaultValue={today()} />
              </label>
              <label>
                Last day
                <input name="ends" type="date" min={today()} />
              </label>
            </div>
            <div className="row">
              <label>
                Uses in total
                <input name="max_uses" type="number" min={1} step={1} placeholder="No limit" />
              </label>
              <label>
                Uses per customer
                <input name="each" type="number" min={1} max={1000} step={1} defaultValue={1} placeholder="No limit" />
              </label>
            </div>
            <label className="switch">
              <input name="first" type="checkbox" /> Only on a customer's first order
            </label>
            <label className="switch">
              <input name="listed" type="checkbox" defaultChecked /> Show it to customers at checkout
            </label>
            <label>
              Note for staff
              <input name="note" maxLength={200} />
            </label>
          </Form>
        </section>
      )}
    </main>
  );
}
