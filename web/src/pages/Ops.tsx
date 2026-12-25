import { useState } from "react";
import { Route, Routes } from "react-router";
import { api, type Me, type Order, type Overview, type Status, usePoll, words } from "../api";
import { LiveMap, type Pin } from "../LiveMap";
import { clock, LABEL, Pill, Problem, rupees, Shell, shortId, since, useNow, useTitle } from "../ui";
import { Account } from "./Account";
import { Coupons } from "./Coupons";
import { Approvals, Audit, Customers, Team } from "./StaffTools";

type Delay = {
  delay_reason: string;
  summary: string;
  confidence: string;
  evidence: Record<string, string | number>;
};
const FLOW: Status[] = ["PLACED", "ACCEPTED", "READY", "PICKED_UP"];

export function Ops() {
  const me = usePoll<Me>("ADMIN", "/auth/me").data;
  useTitle("Operations");
  const level = me?.staff_role;
  const boss = level === "SUPER_ADMIN";
  const acts = boss || level === "OPERATIONS";
  return (
    <Shell
      home="/ops"
      note="Operations"
      links={[
        { to: "/ops", label: "Live map", icon: "map" },
        { to: "/ops/approvals", label: "Approvals", icon: "shield" },
        { to: "/ops/customers", label: "Customers", icon: "people" },
        { to: "/ops/coupons", label: "Coupons", icon: "tag" },
        ...(boss
          ? ([
              { to: "/ops/team", label: "Team", icon: "bag" },
              { to: "/ops/audit", label: "Audit log", icon: "list" },
            ] as const)
          : []),
        { to: "/ops/account", label: "Account", icon: "user" },
      ]}
    >
      <Routes>
        <Route index element={<City />} />
        <Route path="approvals" element={<Approvals acts={acts} />} />
        <Route path="customers" element={<Customers acts={acts} />} />
        <Route path="coupons" element={<Coupons acts={acts} />} />
        <Route path="team" element={me && boss && <Team me={me.id} />} />
        <Route path="audit" element={boss && <Audit />} />
        <Route path="account" element={<Account role="ADMIN" />} />
      </Routes>
    </Shell>
  );
}

function City() {
  const { data, error } = usePoll<Overview>("ADMIN", "/operations/overview", 2500);
  const [picked, setPicked] = useState<string | null>(null);
  const now = useNow();
  const chosen = data?.active_orders.find((o) => o.id === picked);
  const pins: Pin[] = [
    ...(data?.riders ?? []).map((r) => ({
      id: r.id,
      kind: "rider" as const,
      lat: r.lat,
      lng: r.lng,
      label: `Rider ${shortId(r.id)}, ${r.active_orders} of ${r.capacity} orders`,
      faded: r.active_orders === 0,
    })),
    ...(data?.active_orders ?? [])
      .filter((o) => !chosen || o === chosen)
      .flatMap((o): Pin[] => [
        { id: `r${o.restaurant_id}`, kind: "restaurant", label: o.restaurant.name, lat: o.restaurant.lat, lng: o.restaurant.lng },
        ...(o.delivery_address
          ? [{ id: `h${o.id}`, kind: "home" as const, label: `#${shortId(o.id)}`, lat: o.delivery_address.lat, lng: o.delivery_address.lng }]
          : []),
      ]),
  ];
  const unique = [...new Map(pins.map((p) => [p.id, p])).values()];

  return (
      <main className="ops">
        <Problem>{error}</Problem>
        <dl className="figures">
          {FLOW.map((s) => (
            <div key={s} className={s}>
              <dt>{LABEL[s]}</dt>
              <dd>{data?.active_by_status[s] ?? 0}</dd>
            </div>
          ))}
          <div>
            <dt>Riders online</dt>
            <dd>{data?.riders_online ?? 0}</dd>
          </div>
          <div>
            <dt>Delivered, 24 h</dt>
            <dd>{data?.delivered_24h ?? 0}</dd>
          </div>
          <div>
            <dt>Average order time</dt>
            <dd>
              {data?.average_delivery_minutes_24h ?? "–"} <small>min</small>
            </dd>
          </div>
          <div>
            <dt>Offers missed, 24 h</dt>
            <dd>{data?.offers_expired_24h ?? 0}</dd>
          </div>
        </dl>
        <LiveMap label="Riders and active orders" pins={unique} fitKey={`${picked}-${data?.riders_online}-${data?.active_orders.map((o) => o.id)}`} />
        <section className="board">
          <h1>Active orders</h1>
          {data?.active_orders.length === 0 && <p>Nothing in progress. New orders appear here by themselves.</p>}
          <table>
            <tbody>
              {data?.active_orders.map((o) => (
                <tr key={o.id} className={o.id === picked ? "picked" : ""}>
                  <td>
                    <button className="link" onClick={() => setPicked(o.id === picked ? null : o.id)}>
                      #{shortId(o.id)}
                    </button>
                  </td>
                  <td>{o.restaurant.name}</td>
                  <td>
                    <Pill status={o.status} />
                  </td>
                  <td>{since(o.created_at, now)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {chosen && <Detail key={chosen.id} order={chosen} />}
        </section>
      </main>
  );
}

function Detail({ order }: { order: Order }) {
  const [delay, setDelay] = useState<Delay | null>(null);
  const [problem, setProblem] = useState("");
  const times: [string, string | null][] = [
    ["Placed", order.created_at],
    ["Accepted", order.accepted_at],
    ["Ready", order.ready_at],
    ["Picked up", order.picked_up_at],
  ];
  return (
    <aside className="ticket detail">
      <h2>
        #{shortId(order.id)} from {order.restaurant.name}
      </h2>
      <p>
        {rupees(order.total)}, payment {words(order.payment_status)},{" "}
        {order.rider_id ? `rider ${order.rider_name ?? shortId(order.rider_id)}` : "no rider yet"}
      </p>
      <p>{times.flatMap(([label, t]) => (t ? [`${label} ${clock(t)}`] : [])).join(", ")}</p>
      <button
        className="secondary"
        onClick={() =>
          api<Delay>("ADMIN", "/support/ask", {
            body: { order_id: order.id, mode: "DELAY_CLASSIFICATION" },
          }).then(setDelay, (e: Error) => setProblem(e.message))
        }
      >
        Why is it late?
      </button>
      <Problem>{problem}</Problem>
      {delay && (
        <div className="delay">
          <strong>{delay.delay_reason === "UNKNOWN" ? "No delay found" : words(delay.delay_reason)}</strong>
          <p>{delay.summary}</p>
          <small>
            {delay.evidence.offers_sent} offers sent, {delay.evidence.offers_expired} missed.{" "}
            {words(delay.confidence)} confidence.
          </small>
        </div>
      )}
    </aside>
  );
}
