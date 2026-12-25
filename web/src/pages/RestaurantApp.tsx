import { type FormEvent, useEffect, useState } from "react";
import { NavLink, Route, Routes } from "react-router";
import { api, type Me, type MenuItem, type Order, usePoll } from "../api";
import { Action, Bar, clock, Plate, Problem, rupees, shortId, since, useNow } from "../ui";
import { Account } from "./Account";
import { Apply } from "./Apply";

export function RestaurantApp() {
  const { data: me, error, reload } = usePoll<Me>("RESTAURANT", "/auth/me", 10_000);
  const trading = me?.approval_status === "APPROVED" || me?.approval_status === "SUSPENDED";
  return (
    <div className="page">
      <Bar role="RESTAURANT">
        <strong>{me?.restaurant?.name}</strong>
        <NavLink to="/restaurant" end>
          {trading ? "Orders" : "Application"}
        </NavLink>
        {me?.restaurant_id && <NavLink to="/restaurant/menu">Menu</NavLink>}
      </Bar>
      {!me && <Problem>{error}</Problem>}
      {me?.approval_status === "SUSPENDED" && (
        <p className="notice">
          Your restaurant is suspended, so customers can't order. {me.review_note} You can finish the orders you have.
        </p>
      )}
      <Routes>
        <Route index element={me && (trading ? <Rail /> : <Apply me={me} onSent={reload} />)} />
        <Route path="menu" element={me?.restaurant_id && <Menu id={me.restaurant_id} />} />
        <Route path="account" element={<Account role="RESTAURANT" />} />
      </Routes>
    </div>
  );
}

function Rail() {
  const { data, error, reload } = usePoll<{ orders: Order[] }>(
    "RESTAURANT",
    "/orders?active=true&limit=100",
    2500,
  );
  const now = useNow();
  const orders = [...(data?.orders ?? [])].reverse(); // oldest first: cook in order
  const fresh = orders.filter((o) => o.status === "PLACED" && o.payment_status === "SUCCEEDED");
  useEffect(() => {
    document.title = fresh.length ? `(${fresh.length}) New orders` : "Tomato Live";
    return () => void (document.title = "Tomato Live");
  }, [fresh.length]);
  const move = (id: string, status: string, reason?: string) => async () => {
    await api("RESTAURANT", `/orders/${id}/status`, { body: { status, reason } });
    await reload();
  };
  const columns = [
    { title: "New", empty: "New paid orders land here.", orders: fresh },
    { title: "Cooking", empty: "Nothing on the stove.", orders: orders.filter((o) => o.status === "ACCEPTED") },
    { title: "Ready", empty: "Finished food waits here.", orders: orders.filter((o) => o.status === "READY") },
    { title: "Out", empty: "Nobody is out delivering.", orders: orders.filter((o) => o.status === "PICKED_UP") },
  ];
  return (
    <main className="rail">
      <Problem>{error}</Problem>
      {columns.map((c) => (
        <section key={c.title}>
          <h2>
            {c.title} <span>{c.orders.length}</span>
          </h2>
          <div className="clip" />
          {c.orders.length === 0 && <p>{c.empty}</p>}
          {c.orders.map((o) => (
            <article key={o.id} className={`ticket ${o.status}`}>
              <header>
                <h3>#{shortId(o.id)}</h3>
                <time title={`Ordered at ${clock(o.created_at)}`}>
                  {since(o.picked_up_at ?? o.ready_at ?? o.accepted_at ?? o.created_at, now)}
                </time>
              </header>
              <ul>
                {o.items.map((i, n) => (
                  <li key={n}>
                    <b>{i.quantity}</b> {i.name}
                  </li>
                ))}
              </ul>
              {o.customer_name && <p>For {o.customer_name}</p>}
              {o.customer_note && <p className="note">{o.customer_note}</p>}
              {o.status === "PLACED" && <Action run={move(o.id, "ACCEPTED")}>Accept order</Action>}
              {o.status === "ACCEPTED" && <Action run={move(o.id, "READY")}>Food is ready</Action>}
              {o.status === "READY" && (
                <p className="wait">{o.rider_id ? `${o.rider_name ?? "A rider"} is on the way` : "Finding the nearest rider"}</p>
              )}
              {(o.status === "ACCEPTED" || o.status === "READY") && (
                <Action
                  className="quiet danger"
                  run={async () => {
                    const reason = prompt("Why are you cancelling? The customer will see this.");
                    if (reason?.trim()) await move(o.id, "CANCELLED", reason.trim())();
                  }}
                >
                  Cancel
                </Action>
              )}
            </article>
          ))}
        </section>
      ))}
    </main>
  );
}

function Menu({ id }: { id: string }) {
  const path = `/restaurants/${id}/menu`;
  const { data, error, reload } = usePoll<{ items: MenuItem[] }>("RESTAURANT", path);
  const [problem, setProblem] = useState("");
  const add = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    const values = new FormData(form);
    try {
      await api("RESTAURANT", path, {
        body: {
          name: values.get("name"),
          description: String(values.get("description")).trim() || undefined,
          price: Number(values.get("price")),
        },
      });
      form.reset();
      setProblem("");
      await reload();
    } catch (error) {
      setProblem((error as Error).message);
    }
  };
  const change = (item: MenuItem, body: Partial<MenuItem>) =>
    api("RESTAURANT", `${path}/${item.id}`, { method: "PATCH", body })
      .then(() => setProblem(""), (e: Error) => setProblem(e.message))
      .then(reload);
  return (
    <main className="edit-menu">
      <section>
        <h1>Menu</h1>
        <Problem>{error ?? problem}</Problem>
        {data?.items.length === 0 && <p>Add your first dish. Customers can find you once you have one.</p>}
        <ul className="dishes">
          {data?.items.map((i) => (
            <li key={i.id} className={i.is_available ? "" : "off"}>
              <Plate name={i.name} size={56} />
              <div>
                <strong>{i.name}</strong>
                <p>{i.description}</p>
              </div>
              <label className="price">
                ₹
                <input
                  key={i.price}
                  type="number"
                  min="1"
                  step="0.01"
                  defaultValue={i.price}
                  aria-label={`Price of ${i.name}`}
                  onBlur={(e) => {
                    const price = Number(e.target.value);
                    if (price > 0 && price !== i.price) void change(i, { price });
                    else e.target.value = String(i.price);
                  }}
                />
              </label>
              <label className="switch">
                <input
                  type="checkbox"
                  checked={i.is_available}
                  onChange={(e) => void change(i, { is_available: e.target.checked })}
                />
                {i.is_available ? "On sale" : "Sold out"}
              </label>
            </li>
          ))}
        </ul>
      </section>
      <form className="ticket" onSubmit={add}>
        <h2>Add a dish</h2>
        <label>
          Name
          <input name="name" maxLength={200} required />
        </label>
        <label>
          Description
          <input name="description" maxLength={500} />
        </label>
        <label>
          Price in rupees
          <input name="price" type="number" min="1" max="100000" step="0.01" required />
        </label>
        <button className="primary">Add dish</button>
        <small>{data?.items.length ? `Cheapest dish now: ${rupees(data.items[0]!.price)}` : ""}</small>
      </form>
    </main>
  );
}
