import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link, Route, Routes, useNavigate, useParams } from "react-router";
import {
  api,
  CITY,
  type MenuItem,
  type Order,
  type Point,
  type Restaurant,
  type Status,
  usePoll,
  useTracking,
} from "../api";
import { LiveMap, type Pin } from "../LiveMap";
import { Action, Bar, clock, colourOf, Pill, Plate, Problem, rupees } from "../ui";

type Address = Point & { address: string };
const ADDRESS = "tomato-live:address";
const savedAddress = (): Address | null => JSON.parse(localStorage.getItem(ADDRESS) ?? "null");

export function Customer() {
  const [address, setAddress] = useState(savedAddress);
  const [editing, setEditing] = useState(false);
  const save = (next: Address) => {
    localStorage.setItem(ADDRESS, JSON.stringify(next));
    setAddress(next);
    setEditing(false);
  };
  return (
    <div className="page">
      <Bar role="CUSTOMER">
        <button className="quiet place" onClick={() => setEditing(true)}>
          {address ? address.address : "Set delivery address"}
        </button>
        <Link to="/customer/orders">Your orders</Link>
      </Bar>
      {editing && <AddressForm start={address} onSave={save} onClose={() => setEditing(false)} />}
      <Routes>
        <Route index element={<Browse />} />
        <Route
          path="r/:id"
          element={<MenuPage address={address} askAddress={() => setEditing(true)} />}
        />
        <Route path="orders" element={<History />} />
        <Route path="o/:id" element={<Follow />} />
      </Routes>
    </div>
  );
}

function AddressForm({
  start,
  onSave,
  onClose,
}: {
  start: Address | null;
  onSave: (a: Address) => void;
  onClose: () => void;
}) {
  const [point, setPoint] = useState<Point>(start ?? { lat: CITY.lat + 0.006, lng: CITY.lng + 0.007 });
  const [fit, setFit] = useState(0);
  const [note, setNote] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => dialog.current?.showModal(), []);
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    onSave({ ...point, address: String(new FormData(e.currentTarget).get("address")).trim() });
  };
  return (
    <dialog ref={dialog} onClose={onClose} className="address">
      <form onSubmit={submit}>
        <h2>Where should we bring it?</h2>
        <LiveMap
          label="Delivery location"
          pins={[{ id: "home", kind: "home", lat: point.lat, lng: point.lng }]}
          fitKey={String(fit)}
          onPick={setPoint}
        />
        <p>
          Tap the map to move the pin.{" "}
          <button
            type="button"
            className="link"
            onClick={() =>
              navigator.geolocation.getCurrentPosition(
                (p) => {
                  setPoint({ lat: p.coords.latitude, lng: p.coords.longitude });
                  setFit(fit + 1);
                  setNote("");
                },
                () => setNote("Your location isn't available. Place the pin by hand."),
              )
            }
          >
            Use my location
          </button>
        </p>
        <Problem>{note}</Problem>
        <label>
          Address
          <input
            name="address"
            defaultValue={start?.address}
            placeholder="Flat, building, street"
            pattern=".*\S.*"
            maxLength={500}
            required
          />
        </label>
        <div className="row">
          <button className="primary">Save address</button>
          <button type="button" className="quiet" onClick={onClose}>
            Cancel
          </button>
        </div>
      </form>
    </dialog>
  );
}

function Browse() {
  const { data, error } = usePoll<{ restaurants: Restaurant[] }>("CUSTOMER", "/restaurants");
  const live = usePoll<{ orders: Order[] }>("CUSTOMER", "/orders?active=true", 5000);
  return (
    <main className="browse">
      {live.data?.orders.map((o) => (
        <Link key={o.id} to={`/customer/o/${o.id}`} className="live-strip">
          <strong>{o.restaurant.name}</strong>
          <span>{o.payment_status === "PENDING" ? "Waiting for payment" : HEADLINE[o.status]}</span>
          <span className="go">{o.payment_status === "PENDING" ? "Pay now" : "Follow"}</span>
        </Link>
      ))}
      <h1>What are you in the mood for?</h1>
      <Problem>{error}</Problem>
      {data?.restaurants.length === 0 && <p>No restaurants are open yet. Check back soon.</p>}
      <ul className="restaurants">
        {data?.restaurants.map((r) => (
          <li key={r.id}>
            <Link to={`/customer/r/${r.id}`}>
              <span className="table" style={{ background: colourOf(r.name) }}>
                <Plate name={r.name} size={112} />
                <Plate name={r.address} size={72} />
              </span>
              <strong>{r.name}</strong>
              <span>{r.address}</span>
              <span>
                {r.item_count} {r.item_count === 1 ? "dish" : "dishes"}, from {rupees(r.price_from)}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </main>
  );
}

function MenuPage({ address, askAddress }: { address: Address | null; askAddress: () => void }) {
  const { id } = useParams();
  const go = useNavigate();
  const menu = usePoll<{ items: MenuItem[] }>("CUSTOMER", `/restaurants/${id}/menu`);
  const all = usePoll<{ restaurants: Restaurant[] }>("CUSTOMER", "/restaurants");
  const [basket, setBasket] = useState<Record<string, number>>({});
  const [note, setNote] = useState("");
  // One key per basket: pressing the button again after a lost reply cannot order twice.
  const key = useRef({ basket: "", value: "" });
  const ticket = useRef<HTMLElement>(null);
  const place = all.data?.restaurants.find((r) => r.id === id);
  const lines = (menu.data?.items ?? []).filter((i) => basket[i.id]);
  const total = lines.reduce((sum, i) => sum + i.price * basket[i.id]!, 0);
  const change = (item: string, by: number) =>
    setBasket((b) => ({ ...b, [item]: Math.min(20, Math.max(0, (b[item] ?? 0) + by)) }));

  const order = async () => {
    if (!address) return askAddress();
    const body = {
      restaurant_id: id,
      items: lines.map((i) => ({ menu_item_id: i.id, quantity: basket[i.id] })),
      delivery_address: address,
      customer_note: note.trim() || undefined,
    };
    const contents = JSON.stringify(body);
    if (key.current.basket !== contents)
      key.current = { basket: contents, value: crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}` };
    const created = await api<Order>("CUSTOMER", "/orders", {
      body,
      headers: { "Idempotency-Key": key.current.value },
    });
    go(`/customer/o/${created.id}`, { replace: true });
  };

  return (
    <main className="menu">
      <section>
        <h1>{place?.name ?? "Menu"}</h1>
        <p>{place?.address}</p>
        <Problem>{menu.error}</Problem>
        <ul className="dishes">
          {menu.data?.items.map((i) => (
            <li key={i.id}>
              <Plate name={i.name} />
              <div>
                <strong>{i.name}</strong>
                <p>{i.description}</p>
                <span>{rupees(i.price)}</span>
              </div>
              {basket[i.id] ? (
                <div className="stepper">
                  <button onClick={() => change(i.id, -1)} aria-label={`One less ${i.name}`}>
                    −
                  </button>
                  <output>{basket[i.id]}</output>
                  <button onClick={() => change(i.id, 1)} aria-label={`One more ${i.name}`}>
                    +
                  </button>
                </div>
              ) : (
                <button className="secondary" onClick={() => change(i.id, 1)} aria-label={`Add ${i.name}`}>
                  Add
                </button>
              )}
            </li>
          ))}
        </ul>
        {lines.length > 0 && (
          <button
            className="primary to-basket"
            onClick={() => ticket.current?.scrollIntoView({ behavior: "smooth" })}
          >
            <span>View your order</span>
            <span>{rupees(total)}</span>
          </button>
        )}
      </section>
      <aside ref={ticket} className={`basket ticket${lines.length ? "" : " empty"}`}>
        <h2>Your order</h2>
        {lines.length === 0 ? (
          <p>Add a dish to get started.</p>
        ) : (
          <>
            <ul>
              {lines.map((i) => (
                <li key={i.id}>
                  <span>
                    {basket[i.id]} × {i.name}
                  </span>
                  <span>{rupees(i.price * basket[i.id]!)}</span>
                </li>
              ))}
            </ul>
            <label>
              Note for the kitchen
              <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} />
            </label>
            <p className="sum">
              <span>Total</span>
              <strong>{rupees(total)}</strong>
            </p>
            <Action run={order}>{address ? "Place order" : "Set address to order"}</Action>
          </>
        )}
      </aside>
    </main>
  );
}

function History() {
  const { data, error } = usePoll<{ orders: Order[] }>("CUSTOMER", "/orders", 5000);
  return (
    <main className="history">
      <h1>Your orders</h1>
      <Problem>{error}</Problem>
      {data?.orders.length === 0 && (
        <p>
          Nothing yet. <Link to="/customer">Find something to eat</Link>
        </p>
      )}
      <ul>
        {data?.orders.map((o) => (
          <li key={o.id}>
            <Link to={`/customer/o/${o.id}`}>
              <Plate name={o.items[0]?.name ?? o.id} size={52} />
              <span>
                <strong>{o.restaurant.name}</strong>
                <small>{o.items.map((i) => `${i.quantity} × ${i.name}`).join(", ")}</small>
              </span>
              <span>{rupees(o.total)}</span>
              <Pill status={o.status} />
            </Link>
          </li>
        ))}
      </ul>
    </main>
  );
}

const HEADLINE: Record<Status, string> = {
  PLACED: "Waiting for the restaurant",
  ACCEPTED: "Your food is being cooked",
  READY: "Food is ready, finding a rider",
  PICKED_UP: "On the way to you",
  DELIVERED: "Delivered. Enjoy!",
  CANCELLED: "This order was cancelled",
};

function Follow() {
  const { id = "" } = useParams();
  const track = useTracking("CUSTOMER", id);
  const { data: order, error, reload } = usePoll<Order>("CUSTOMER", `/orders/${id}`, 10000);
  // The stream says that something changed; the order has the times and names.
  const riderKnown = track.rider !== null;
  useEffect(() => void reload(), [track.status, riderKnown, reload]);
  if (!order) return <main className="follow-empty">{error && <Problem>{error}</Problem>}</main>;

  const status = track.status ?? order.status;
  const unpaid = order.payment_status === "PENDING" && status === "PLACED";
  const finished = status === "DELIVERED" || status === "CANCELLED";
  const home = order.delivery_address!;
  const rider = finished ? null : track.rider;
  const pins: Pin[] = [
    { id: "restaurant", kind: "restaurant", label: order.restaurant.name, ...at(order.restaurant) },
    { id: "home", kind: "home", label: "You", ...at(home) },
    ...(rider
      ? [{ id: "rider", kind: "rider" as const, label: "Your rider", faded: rider.stale, ...at(rider) }]
      : []),
  ];
  const line = finished
    ? undefined
    : [
        ...(rider ? [at(rider)] : []),
        ...(status === "PICKED_UP" && rider ? [] : [at(order.restaurant)]),
        at(home),
      ];
  const headline = unpaid
    ? "Pay to send it to the kitchen"
    : status === "READY" && (rider || order.rider_id)
      ? "A rider is collecting your food"
      : HEADLINE[status];

  return (
    <main className="follow">
      <LiveMap label="Your order on the map" pins={pins} line={line} />
      <section className="sheet">
        {track.minutes !== null && !finished && (
          <p className="eta" aria-live="polite">
            <b>{track.minutes}</b> min
          </p>
        )}
        <h1 aria-live="polite">{headline}</h1>
        {rider?.stale && <p>Your rider's signal dropped. The map shows where they were last seen.</p>}
        {!track.connected && !finished && track.status && <p>Reconnecting…</p>}
        {order.cancellation_reason && <p>Reason: {order.cancellation_reason}</p>}
        {unpaid && (
          <div className="pay">
            <Action
              run={async () => {
                await api("CUSTOMER", "/payments/checkout", { body: { order_id: id } });
                await reload();
              }}
            >
              Pay {rupees(order.total)}
            </Action>
            <small>This is a test payment. No money moves.</small>
          </div>
        )}
        <Steps order={order} status={status} />
        <details open={unpaid}>
          <summary>
            {order.restaurant.name}, {rupees(order.total)}
          </summary>
          <ul className="lines">
            {order.items.map((i, n) => (
              <li key={n}>
                <span>
                  {i.quantity} × {i.name}
                </span>
                <span>{rupees(i.subtotal)}</span>
              </li>
            ))}
          </ul>
          <p>To {home.address}</p>
        </details>
        <Help orderId={id} />
        {status === "PLACED" && (
          <Action
            className="quiet danger"
            run={async () => {
              if (!confirm("Cancel this order?")) return;
              await api("CUSTOMER", `/orders/${id}/status`, { body: { status: "CANCELLED" } });
              await reload();
            }}
          >
            Cancel order
          </Action>
        )}
      </section>
    </main>
  );
}

const at = (p: Point): Point => ({ lat: p.lat, lng: p.lng });

function Steps({ order, status }: { order: Order; status: Status }) {
  if (status === "CANCELLED") return null;
  const steps: [Status, string, string | null][] = [
    ["PLACED", "Order placed", order.created_at],
    ["ACCEPTED", "Restaurant accepted", order.accepted_at],
    ["READY", "Food ready", order.ready_at],
    ["PICKED_UP", "Picked up", order.picked_up_at],
    ["DELIVERED", "Delivered", order.delivered_at],
  ];
  const reached = steps.findIndex(([s]) => s === status);
  return (
    <ol className="steps">
      {steps.map(([s, label, time], n) => (
        <li key={s} className={n <= reached ? "done" : ""} aria-current={n === reached ? "step" : undefined}>
          {label}
          {time && <time>{clock(time)}</time>}
        </li>
      ))}
    </ol>
  );
}

type Answer = { answer: string; generated_by: "model" | "template" };

function Help({ orderId }: { orderId: string }) {
  const [log, setLog] = useState<{ mine: boolean; text: string }[]>([]);
  const [busy, setBusy] = useState(false);
  const ask = async (question: string) => {
    if (!question.trim() || busy) return;
    setBusy(true);
    setLog((l) => [...l, { mine: true, text: question }]);
    const text = await api<Answer>("CUSTOMER", "/support/ask", {
      body: { order_id: orderId, question },
    }).then(
      (a) => a.answer,
      (e: Error) => e.message,
    );
    setLog((l) => [...l, { mine: false, text }]);
    setBusy(false);
  };
  return (
    <div className="help">
      <h2>Need help?</h2>
      <div className="log" aria-live="polite">
        {log.map((m, n) => (
          <p key={n} className={m.mine ? "mine" : ""}>
            {m.text}
          </p>
        ))}
        {busy && <p className="typing">Checking your order…</p>}
      </div>
      <div className="row">
        {["Where is my order?", "Why is it late?"].map((q) => (
          <button key={q} className="chip" disabled={busy} onClick={() => ask(q)}>
            {q}
          </button>
        ))}
      </div>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          const input = e.currentTarget.elements.namedItem("q") as HTMLInputElement;
          void ask(input.value);
          input.value = "";
        }}
      >
        <input name="q" aria-label="Ask about this order" placeholder="Ask about this order" maxLength={2000} />
        <button className="secondary" disabled={busy}>
          Ask
        </button>
      </form>
    </div>
  );
}
