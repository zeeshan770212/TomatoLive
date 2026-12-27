import { useCallback, useEffect, useRef, useState } from "react";
import { Route, Routes } from "react-router";
import { api, type Dashboard, type Me, type Order, type Point, usePages, usePoll } from "../api";
import { type Line, LiveMap, type Pin } from "../LiveMap";
import { useRoute } from "../route";
import { Action, dayAndTime, dishText, km, metres, More, Pill, Problem, rupees, Shell, shortId, useTitle } from "../ui";
import { Account } from "./Account";
import { Apply } from "./Apply";

const PING_MS = 5000;
const ONLINE = "tomato-live:rider-online";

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
  useTitle("Rider");
  const riding = me?.approval_status === "APPROVED" || me?.approval_status === "SUSPENDED";
  return (
    <Shell
      home="/rider"
      note="Rider"
      links={[
        { to: "/rider", label: riding ? "Ride" : "Application", icon: riding ? "bike" : "shield" },
        ...(riding ? ([{ to: "/rider/history", label: "Deliveries", icon: "history" }] as const) : []),
        { to: "/rider/account", label: "Account", icon: "user" },
      ]}
    >
      {!me && <Problem>{error}</Problem>}
      {me?.approval_status === "SUSPENDED" && (
        <p className="notice">You're suspended, so you won't get new orders. {me.review_note}</p>
      )}
      <Routes>
        <Route
          index
          element={me && (riding && me.rider_id ? <Ride id={me.rider_id} /> : <Apply me={me} onSent={reload} />)}
        />
        <Route path="history" element={<Deliveries />} />
        <Route path="account" element={<Account role="RIDER" />} />
      </Routes>
    </Shell>
  );
}

function Deliveries() {
  const pages = usePages<Order>("RIDER", "/orders?active=false", "orders");
  return (
    <main className="desk">
      <h1>Your deliveries</h1>
      <Problem>{pages.error}</Problem>
      {pages.first !== null && !pages.items.length && <p>Finished deliveries are kept here.</p>}
      {pages.items.length > 0 && (
        <div className="scroll panel">
          <table>
            <thead>
              <tr>
                <th>Order</th>
                <th>Time</th>
                <th>Restaurant</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {pages.items.map((o) => (
                <tr key={o.id}>
                  <td>#{shortId(o.id)}</td>
                  <td>{dayAndTime(o.delivered_at ?? o.created_at)}</td>
                  <td>{o.restaurant.name}</td>
                  <td>
                    <Pill status={o.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <More list={pages} />
    </main>
  );
}

function Ride({ id }: { id: string }) {
  const { data, error, reload } = usePoll<Dashboard>("RIDER", `/riders/${id}/dashboard`, 1500);
  // Survives a reload, so a rider with an order does not silently disappear from the map.
  const [on, setOn] = useState(() => localStorage.getItem(ONLINE) === id);
  const [here, setHere] = useState<Point | null>(null);
  const [gpsError, setGpsError] = useState("");
  const [skew, setSkew] = useState(0); // server clock minus this device's
  const position = useRef<Point | null>(null);
  const orders = data?.orders ?? [];
  const stop = nextStop(orders, here);

  useEffect(() => {
    if (data) setSkew(Date.parse(data.server_time) - Date.now());
    if (data?.position && !position.current) {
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
    let last = 0;
    const watch = navigator.geolocation.watchPosition(
      (p) => {
        position.current = { lat: p.coords.latitude, lng: p.coords.longitude };
        if (Date.now() - last > PING_MS - 500) {
          last = Date.now();
          void send(position.current);
        }
      },
      () => setGpsError("We can't see where you are. Allow location for this site, or you won't get orders."),
      { enableHighAccuracy: true },
    );
    // A phone standing still reports nothing, but the rider must stay online.
    const keep = setInterval(() => {
      if (position.current && Date.now() - last > PING_MS - 500) {
        last = Date.now();
        void send(position.current);
      }
    }, PING_MS);
    return () => {
      navigator.geolocation.clearWatch(watch);
      clearInterval(keep);
    };
  }, [on, send]);

  const go = async (accepting: boolean) => {
    await api("RIDER", `/riders/${id}`, { method: "PATCH", body: { accepting_orders: accepting } });
    if (accepting) localStorage.setItem(ONLINE, id);
    else localStorage.removeItem(ONLINE);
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

  const offer = data?.offers[0];
  const way = useRoute("RIDER", stop?.order.id ?? null, stop?.order.status ?? null, here);

  // A phone that goes to sleep stops sending its position, and the rider would go offline.
  useEffect(() => {
    if (!on || !("wakeLock" in navigator)) return;
    let lock: WakeLockSentinel | undefined;
    let over = false;
    const hold = async () => {
      if (document.visibilityState !== "visible") return;
      const got = await navigator.wakeLock.request("screen").catch(() => undefined);
      if (over) void got?.release();
      else lock = got;
    };
    void hold();
    document.addEventListener("visibilitychange", hold);
    return () => {
      over = true;
      document.removeEventListener("visibilitychange", hold);
      void lock?.release();
    };
  }, [on]);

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
  const lines: Line[] = offer
    ? [{ points: [...(here ? [here] : []), offer.pickup, offer.dropoff] }]
    : way.lines.length
      ? way.lines
      : here && stop
        ? [{ points: [here, stop.to] }]
        : [];
  const keep = offer
    ? pins.filter((p) => p.id === "me" || p.id.startsWith(offer.offer_id)).map((p) => p.id)
    : ["me", ...(stop ? [`${stop.order.id}${stop.order.status === "READY" ? "p" : "d"}`] : [])];

  return (
    <main className="ride">
      <LiveMap label="Your route" pins={pins} lines={lines} keep={keep} />
      <section className="sheet">
        <div className="shift">
          <div>
            <h1>{!on ? "You're offline" : orders.length ? `Carrying ${orders.length} of ${data?.capacity}` : offer ? "New order" : "Looking for orders"}</h1>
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
          const next = stop?.order.id === o.id;
          const left = here && to ? ((next && way.metres) || metres(here, to)) : null;
          return (
            <article key={o.id} className={`job${next ? " next" : ""}`}>
              <div>
                <h2>{pickup ? `Collect from ${o.restaurant.name}` : `Deliver to ${o.delivery_address?.address}`}</h2>
                <p>
                  #{shortId(o.id)}
                  {o.customer_name && ` for ${o.customer_name}`}, {o.items.map(dishText).join(", ")}
                </p>
                {pickup && <p>{o.restaurant.address}</p>}
                {!pickup && o.customer_note && <p className="note">{o.customer_note}</p>}
              </div>
              {left !== null && <b className="left">{here && to && metres(here, to) < 40 ? "Here" : km(left)}</b>}
              {to && (
                <a className="secondary" target="_blank" rel="noreferrer" href={`https://www.google.com/maps/dir/?api=1&destination=${to.lat},${to.lng}&travelmode=two-wheeler`}>
                  Directions
                </a>
              )}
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
