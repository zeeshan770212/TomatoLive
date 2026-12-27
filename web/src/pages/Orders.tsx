import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";
import { api, type Order, type Status, usePages, usePoll, useTracking } from "../api";
import { Photo } from "../art";
import { Contact } from "../Contact";
import { LiveMap, type Pin } from "../LiveMap";
import { type Outcome, pay } from "../pay";
import { useRoute } from "../route";
import type { Line } from "../basket";
import { useStore } from "../store";
import { Action, at, BillRows, clock, dayAndTime, dishText, Icon, km, More, Pill, Problem, rupees, shortId, useNow, useTitle } from "../ui";

export const HEADLINE: Record<Status, string> = {
  PLACED: "Waiting for the restaurant",
  ACCEPTED: "Your food is being cooked",
  READY: "Food is ready, finding a rider",
  PICKED_UP: "On the way to you",
  DELIVERED: "Delivered. Enjoy!",
  CANCELLED: "This order was cancelled",
};

function useReorder() {
  const { cart, setCart } = useStore();
  const go = useNavigate();
  return (order: Order) => {
    const lines: Line[] = order.items.flatMap((i) =>
      i.menu_item_id ? [{ item: i.menu_item_id, options: i.options.map((o) => o.id), count: i.quantity }] : [],
    );
    if (cart && !confirm("This replaces what's in your basket. Continue?")) return;
    setCart(lines.length ? { restaurant: { id: order.restaurant_id, name: order.restaurant.name }, lines } : null);
    go(lines.length ? "/checkout" : `/restaurants/${order.restaurant_id}`);
  };
}

export function Orders() {
  const pages = usePages<Order>("CUSTOMER", "/orders", "orders", { ms: 8000 });
  const again = useReorder();
  useTitle("Your orders");
  const over = (o: Order) => o.status === "DELIVERED" || o.status === "CANCELLED";
  const list = [...pages.items].sort((a, b) => Number(over(a)) - Number(over(b)));
  return (
    <main className="band history">
      <h1>Your orders</h1>
      <Problem>{pages.error}</Problem>
      {pages.first !== null && !list.length && (
        <div className="nobody">
          <h3>No orders yet</h3>
          <p>Your orders and receipts will be kept here.</p>
          <Link className="primary" to="/restaurants">
            Find something to eat
          </Link>
        </div>
      )}
      <ul>
        {list.map((o) => (
          <li key={o.id}>
            <Photo url={o.restaurant.photo_url} name={o.restaurant.name} />
            <div>
              <strong>{o.restaurant.name}</strong> <Pill status={o.status} />
              <p>{o.items.map(dishText).join(", ")}</p>
              <small>
                {dayAndTime(o.created_at)}, {rupees(o.total)}
              </small>
            </div>
            <div className="row">
              <Link className={over(o) ? "secondary" : "primary"} to={`/orders/${o.id}`}>
                {over(o) ? "Details" : o.payment_status === "PENDING" ? "Pay now" : "Track order"}
              </Link>
              {over(o) && (
                <button className="secondary" onClick={() => again(o)}>
                  Order again
                </button>
              )}
            </div>
          </li>
        ))}
      </ul>
      <More list={pages} />
    </main>
  );
}

export function OrderPage() {
  const { id = "" } = useParams();
  const track = useTracking("CUSTOMER", id);
  const { data: order, error, reload } = usePoll<Order>("CUSTOMER", `/orders/${id}`, 10000);
  const again = useReorder();
  useTitle(order ? `Order from ${order.restaurant.name}` : "Your order");
  // The stream says that something changed; the order has the times and names.
  const riderKnown = track.rider !== null;
  useEffect(() => void reload(), [track.status, riderKnown, reload]);
  const way = useRoute("CUSTOMER", order ? id : null, track.status ?? order?.status ?? null, track.rider);
  if (!order)
    return (
      <main className="band results">
        <Problem>{error}</Problem>
        {error && <Link to="/orders">Back to your orders</Link>}
      </main>
    );

  const status = track.status ?? order.status;
  const unpaid = order.payment_status === "PENDING" && status === "PLACED";
  const finished = status === "DELIVERED" || status === "CANCELLED";
  const home = order.delivery_address!;
  const rider = finished ? null : track.rider;
  const pins: Pin[] = [
    { id: "restaurant", kind: "restaurant", label: order.restaurant.name, ...at(order.restaurant) },
    { id: "home", kind: "home", label: "You", ...at(home) },
    ...(rider
      ? [{ id: "rider", kind: "rider" as const, label: order.rider_name ?? "Your rider", faded: rider.stale, ...at(rider) }]
      : []),
  ];
  // Once a rider is moving, look at the stretch they are on; before that, at the whole journey.
  const keep = rider ? ["rider", status === "PICKED_UP" ? "home" : "restaurant"] : ["restaurant", "home"];
  const headline = unpaid
    ? "Pay to send it to the kitchen"
    : status === "READY" && (rider || order.rider_id)
      ? `${order.rider_name ?? "A rider"} is collecting your food`
      : HEADLINE[status];

  return (
    <main className="follow">
      <LiveMap label="Your order on the map" pins={pins} lines={way.lines} keep={keep} />
      <section className="sheet">
        <Link to="/orders" className="soft">
          Your orders
        </Link>
        {track.minutes !== null && !finished && (
          <p className="eta" aria-live="polite">
            <b>{track.minutes}</b> min
          </p>
        )}
        <h1 aria-live="polite">{headline}</h1>
        {rider && !rider.stale && way.metres !== null && (
          <p className="soft">
            {order.rider_name ?? "Your rider"} is {km(way.metres)} from {status === "PICKED_UP" ? "you" : "the restaurant"}
          </p>
        )}
        {rider?.stale && <p className="notice">Your rider's signal dropped. The map shows where they were last seen.</p>}
        {!track.connected && !finished && track.status && <p className="soft">Reconnecting…</p>}
        {status === "ACCEPTED" && order.ready_by && <Promise by={order.ready_by} />}
        {status === "CANCELLED" && <Cancelled order={order} />}
        {unpaid && <Pay order={order} reload={reload} />}
        {order.delivery_code && status === "PICKED_UP" && (
          <div className="handover">
            <p>
              Your delivery code
              <b>{order.delivery_code}</b>
            </p>
            <small>Tell it to {order.rider_name ?? "your rider"} only when you have your food.</small>
          </div>
        )}
        {order.rider_id && !finished && (
          <Contact role="CUSTOMER" orderId={id} who={order.rider_name ?? "your rider"} quick={["I'm coming down", "Please call when you're here"]} />
        )}
        <Steps order={order} status={status} />
        <section>
          <h2>{order.restaurant.name}</h2>
          <p className="soft">
            Order #{shortId(order.id)}, {dayAndTime(order.created_at)}
          </p>
          <ul className="receipt">
            {order.items.map((i, n) => (
              <li key={n}>
                <span>{dishText(i)}</span>
                <span>{rupees(i.subtotal)}</span>
              </li>
            ))}
          </ul>
          <BillRows bill={order} label="Total" />
          <p className="to">
            <Icon name="pin" size={18} /> {home.address}
          </p>
          {finished && (
            <button className="secondary" onClick={() => again(order)}>
              Order again
            </button>
          )}
        </section>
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

function Pay({ order, reload }: { order: Order; reload: () => Promise<void> }) {
  const go = useNavigate();
  const fromCheckout = useLocation().state?.pay === true;
  const started = useRef(false);
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [problem, setProblem] = useState("");
  const run = useCallback(async () => {
    setBusy(true);
    setProblem("");
    try {
      setOutcome(await pay(order.id, () => setBusy(false)));
      await reload();
    } catch (e) {
      setProblem((e as Error).message);
    } finally {
      setBusy(false);
    }
  }, [order.id, reload]);
  useEffect(() => {
    if (!fromCheckout || started.current) return;
    started.current = true;
    go(".", { replace: true, state: null }); // so that a refresh doesn't open the window again
    void run();
  }, [fromCheckout, go, run]);

  if (outcome === "CHECKING")
    return <p className="notice">We're confirming your payment. This can take a minute, and you don't need to pay again.</p>;
  return (
    <div className="pay">
      {outcome === "CLOSED" && <p>You haven't paid yet. We'll hold your order for a few minutes.</p>}
      <button type="button" className="primary" disabled={busy} aria-busy={busy} onClick={run}>
        Pay {rupees(order.total)}
      </button>
      <Problem>{problem}</Problem>
      <small>Payments are in test mode. No money is taken.</small>
    </div>
  );
}

/** The restaurant's own estimate for the food, not for its arrival. */
function Promise({ by }: { by: string }) {
  return useNow() < Date.parse(by) ? (
    <p>Should be ready around {clock(by)}</p>
  ) : (
    <p className="notice">The restaurant is running late. It expected to be done by {clock(by)}.</p>
  );
}

function Cancelled({ order }: { order: Order }) {
  const who = {
    CUSTOMER: "You cancelled it.",
    RESTAURANT: `${order.restaurant.name} couldn't make it.`,
    ADMIN: "Our team cancelled it.",
    SYSTEM: null,
  }[order.cancelled_by ?? "SYSTEM"];
  return (
    <>
      <p>{[who, order.cancellation_reason].filter(Boolean).join(" ")}</p>
      {order.payment_status === "SUCCEEDED" && <p>We're sending your {rupees(order.total)} back to you.</p>}
      {order.payment_status === "REFUNDED" && (
        <p>We've sent your {rupees(order.total)} back. Your bank can take 5 to 7 working days to show it.</p>
      )}
    </>
  );
}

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

function Help({ orderId }: { orderId: string }) {
  const [log, setLog] = useState<{ mine: boolean; text: string }[]>([]);
  const [busy, setBusy] = useState(false);
  const ask = async (question: string) => {
    if (!question.trim() || busy) return;
    setBusy(true);
    setLog((l) => [...l, { mine: true, text: question }]);
    const text = await api<{ answer: string }>("CUSTOMER", "/support/ask", { body: { order_id: orderId, question } }).then(
      (a) => a.answer,
      (e: Error) => e.message,
    );
    setLog((l) => [...l, { mine: false, text }]);
    setBusy(false);
  };
  return (
    <section className="help">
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
    </section>
  );
}
