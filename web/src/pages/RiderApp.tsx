import { useCallback, useEffect, useRef, useState } from "react";
import { Link, Route, Routes } from "react-router";
import { api, CITY, type Dashboard, type Me, type Order, type Point, usePoll } from "../api";
import { LiveMap, type Pin } from "../LiveMap";
import { Action, Bar, km, Problem, rupees, shortId } from "../ui";
import { Account } from "./Account";
import { Apply } from "./Apply";

const PING_MS = 2000;
const SPEED_KMPH = 20;

const metres = (a: Point, b: Point) => {
  const x = (b.lng - a.lng) * 111320 * Math.cos((a.lat * Math.PI) / 180);
  return Math.hypot(x, (b.lat - a.lat) * 111320);
};
const towards = (a: Point, b: Point, step: number): Point => {
  const left = metres(a, b);
  if (left <= step) return { lat: b.lat, lng: b.lng };
  return { lat: a.lat + ((b.lat - a.lat) * step) / left, lng: a.lng + ((b.lng - a.lng) * step) / left };
};
/** Collect everything first, then deliver the nearest. */
function nextStop(orders: Order[], from: Point | null): { order: Order; to: Point } | null {
  const pickups = orders.filter((o) => o.status === "READY");
  const stops = (pickups.length ? pickups : orders).map((order) => ({
    order,
    to: order.status === "READY" ? order.restaurant : (order.delivery_address as Point),
  }));
  if (from) stops.sort((a, b) => metres(from, a.to) - metres(from, b.to));
  return stops[0] ?? null;
}

export function RiderApp() {
  const { data: me, error, reload } = usePoll<Me>("RIDER", "/auth/me", 10_000);
  const riding = me?.approval_status === "APPROVED" || me?.approval_status === "SUSPENDED";
  return (
    <div className="page rider-page">
      <Bar role="RIDER">
        <Link to="/rider">{riding ? "Ride" : "Application"}</Link>
      </Bar>
      {!me && <Problem>{error}</Problem>}
      {me?.approval_status === "SUSPENDED" && (
        <p className="notice">You're suspended, so you won't get new orders. {me.review_note}</p>
      )}
      <Routes>
        <Route
          index
          element={me && (riding && me.rider_id ? <Ride id={me.rider_id} /> : <Apply me={me} onSent={reload} />)}
        />
        <Route path="account" element={<Account role="RIDER" />} />
      </Routes>
    </div>
  );
}

function Ride({ id }: { id: string }) {
  const { data, error, reload } = usePoll<Dashboard>("RIDER", `/riders/${id}/dashboard`, 1500);
  const [on, setOn] = useState(false);
  const [simulate, setSimulate] = useState(true);
  const [fast, setFast] = useState(true);
  const [auto, setAuto] = useState(false);
  const [here, setHere] = useState<Point | null>(null);
  const [gpsError, setGpsError] = useState("");
  const [skew, setSkew] = useState(0); // server clock minus this device's
  const position = useRef<Point | null>(null);
  const orders = data?.orders ?? [];
  const stop = nextStop(orders, here);
  const target = useRef<Point | null>(null);
  target.current = stop?.to ?? null;

  useEffect(() => {
    if (data) setSkew(Date.parse(data.server_time) - Date.now());
    if (data?.position && !position.current) {
      position.current = data.position;
      setHere(data.position);
    }
  }, [data]);

  const send = useCallback(
    async (point: Point) => {
      position.current = point;
      setHere(point);
      try {
        await api("RIDER", `/riders/${id}/location`, { body: { lat: point.lat, lng: point.lng } });
        setGpsError("");
      } catch (e) {
        setGpsError((e as Error).message);
      }
    },
    [id],
  );

  useEffect(() => {
    if (!on) return;
    if (!simulate) {
      let last = 0;
      const watch = navigator.geolocation.watchPosition(
        (p) => {
          position.current = { lat: p.coords.latitude, lng: p.coords.longitude };
          if (Date.now() - last > PING_MS) {
            last = Date.now();
            void send(position.current);
          }
        },
        () => setGpsError("Your location isn't available. Allow it in the browser, or simulate the ride."),
        { enableHighAccuracy: true },
      );
      // A phone standing still reports nothing, but the rider must stay online.
      const keep = setInterval(() => {
        if (position.current && Date.now() - last > 5000) void send(position.current);
      }, 5000);
      return () => {
        navigator.geolocation.clearWatch(watch);
        clearInterval(keep);
      };
    }
    const metresPerPing = ((SPEED_KMPH * (fast ? 8 : 1)) / 3.6) * (PING_MS / 1000);
    const tick = () => {
      const from = position.current ?? {
        lat: CITY.lat + (Math.random() - 0.5) * 0.012,
        lng: CITY.lng + (Math.random() - 0.5) * 0.012,
      };
      void send(target.current ? towards(from, target.current, metresPerPing) : from);
    };
    tick();
    const timer = setInterval(tick, PING_MS);
    return () => clearInterval(timer);
  }, [on, simulate, fast, send]);

  const go = async (accepting: boolean) => {
    await api("RIDER", `/riders/${id}`, { method: "PATCH", body: { accepting_orders: accepting } });
    setOn(accepting);
    await reload();
  };
  const accept = useCallback(
    async (offer: string) => {
      try {
        await api("RIDER", `/riders/${id}/offers/${offer}/accept`, { method: "POST" });
      } finally {
        await reload();
      }
    },
    [id, reload],
  );
  const advance = useCallback(
    async (order: Order) => {
      const status = order.status === "READY" ? "PICKED_UP" : "DELIVERED";
      await api("RIDER", `/orders/${order.id}/status`, { body: { status } });
      await reload();
    },
    [reload],
  );

  const arrived = !!(here && stop && metres(here, stop.to) < 40);
  const offer = data?.offers[0];
  const working = useRef(false);
  useEffect(() => {
    if (!auto || !on || working.current) return;
    const next = offer ? () => accept(offer.offer_id) : arrived && stop ? () => advance(stop.order) : null;
    if (!next) return;
    working.current = true;
    void next()
      .catch(() => undefined) // refused, or offline: the next refresh tries again
      .finally(() => (working.current = false));
  }, [data, auto, on, offer, arrived, stop, accept, advance]);

  const pins: Pin[] = [];
  if (here) pins.push({ id: "me", kind: "rider", label: "You", ...here });
  if (offer) {
    pins.push({ id: `${offer.offer_id}p`, kind: "restaurant", label: offer.pickup.name, lat: offer.pickup.lat, lng: offer.pickup.lng });
    pins.push({ id: `${offer.offer_id}d`, kind: "home", ...offer.dropoff });
  }
  for (const o of orders) {
    if (o.status === "READY")
      pins.push({ id: `${o.id}p`, kind: "restaurant", label: o.restaurant.name, lat: o.restaurant.lat, lng: o.restaurant.lng });
    if (o.delivery_address) pins.push({ id: `${o.id}d`, kind: "home", lat: o.delivery_address.lat, lng: o.delivery_address.lng });
  }
  const line = offer
    ? [...(here ? [here] : []), offer.pickup, offer.dropoff]
    : here && stop
      ? [here, stop.to]
      : undefined;

  return (
    <main className="ride">
      <LiveMap dark label="Your route" pins={pins} line={line} />
      <section className="sheet">
        <div className="shift">
          <div>
            <h1>{!on ? "You're off shift" : orders.length ? `Carrying ${orders.length} of ${data?.capacity}` : offer ? "New order" : "Looking for orders"}</h1>
            <p>{data?.delivered_today ?? 0} delivered in the last 24 hours</p>
          </div>
          <Action className={on ? "secondary" : "primary"} run={() => go(!on)}>
            {on ? "Go offline" : "Go online"}
          </Action>
        </div>
        <Problem>{gpsError || error}</Problem>

        {on &&
          data?.offers.map((o) => (
            <article key={o.offer_id} className="offer">
              <Countdown until={Date.parse(o.expires_at) - skew} length={Date.parse(o.expires_at) - Date.parse(o.offered_at)} />
              <div>
                <h2>{o.pickup.name}</h2>
                <p>
                  {o.distance_to_pickup_m !== null && `${km(o.distance_to_pickup_m)} to pickup, `}
                  then {km(metres(o.pickup, o.dropoff))} to deliver
                </p>
                <p>Order value {rupees(o.total)}</p>
              </div>
              <Action run={() => accept(o.offer_id)}>Accept</Action>
            </article>
          ))}

        {orders.map((o) => {
          const pickup = o.status === "READY";
          const to: Point | null = pickup ? o.restaurant : o.delivery_address;
          return (
            <article key={o.id} className={`job${stop?.order.id === o.id ? " next" : ""}`}>
              <div>
                <h2>{pickup ? `Collect from ${o.restaurant.name}` : `Deliver to ${o.delivery_address?.address}`}</h2>
                <p>
                  #{shortId(o.id)}
                  {o.customer_name && ` for ${o.customer_name}`}, {o.items.map((i) => `${i.quantity} × ${i.name}`).join(", ")}
                </p>
                {pickup && <p>{o.restaurant.address}</p>}
                {!pickup && o.customer_note && <p className="note">{o.customer_note}</p>}
              </div>
              {here && to && <b className="left">{metres(here, to) < 40 ? "Here" : km(metres(here, to))}</b>}
              <Action
                run={async () => {
                  // "Delivered" appears where "Picked up" was, so a double tap must not finish the order.
                  const far = !pickup && here && to && metres(here, to) > 200;
                  if (far && !confirm(`You are ${km(metres(here, to))} away. Mark it delivered?`)) return;
                  await advance(o);
                }}
              >{pickup ? "Picked up" : "Delivered"}</Action>
            </article>
          );
        })}

        <details>
          <summary>Ride settings</summary>
          <label className="switch">
            <input type="checkbox" checked={simulate} onChange={(e) => setSimulate(e.target.checked)} />
            Simulate my movement (turn off to use GPS)
          </label>
          <label className="switch">
            <input type="checkbox" checked={fast} disabled={!simulate} onChange={(e) => setFast(e.target.checked)} />
            Ride 8 times faster
          </label>
          <label className="switch">
            <input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />
            Accept and deliver automatically
          </label>
        </details>
      </section>
    </main>
  );
}

function Countdown({ until, length }: { until: number; length: number }) {
  const [left, setLeft] = useState(until - Date.now());
  useEffect(() => {
    const timer = setInterval(() => setLeft(until - Date.now()), 250);
    return () => clearInterval(timer);
  }, [until]);
  const part = Math.max(0, Math.min(1, left / length));
  return (
    <svg className="countdown" viewBox="0 0 64 64" role="timer" aria-label={`${Math.ceil(left / 1000)} seconds left`}>
      <circle cx="32" cy="32" r="28" />
      <circle className="left" cx="32" cy="32" r="28" pathLength="1" strokeDasharray={`${part} 1`} transform="rotate(-90 32 32)" />
      <text x="32" y="33">{Math.max(0, Math.ceil(left / 1000))}</text>
    </svg>
  );
}
