import { useEffect, useState } from "react";
import { Link, Route, Routes } from "react-router";
import { api, type FoodType, type Me, type MenuItem, type Order, type Restaurant, uploadPhoto, usePages, usePoll } from "../api";
import { Drawn, Photo } from "../art";
import { hasSizes } from "../basket";
import {
  Action, bySection, clock, CodeForm, dayAndTime, Dialog, dishText, FoodMark, Form, hour, Icon, More, Pill, Problem, rupees, Shell, shortId, since, useNow, useTitle,
} from "../ui";
import { Account } from "./Account";
import { Apply } from "./Apply";
import { OptionsDialog } from "./Choices";

const CUISINES = [
  "Andhra", "Bakery", "Bengali", "Beverages", "Biryani", "Burgers", "Cafe", "Chaat", "Chinese", "Desserts", "Fast food",
  "Gujarati", "Healthy", "Hyderabadi", "Ice cream", "Italian", "Kebabs", "Kerala", "Mughlai", "North Indian", "Pizza",
  "Rajasthani", "Rolls", "Seafood", "South Indian", "Sweets", "Thali",
];

export function RestaurantApp() {
  const { data: me, error, reload } = usePoll<Me>("RESTAURANT", "/auth/me", 10_000);
  const id = me?.restaurant_id ?? null;
  const trading = me?.approval_status === "APPROVED" || me?.approval_status === "SUSPENDED";
  const page = usePoll<Restaurant>("RESTAURANT", id && `/restaurants/${id}`, 30_000);
  const active = usePages<Order>("RESTAURANT", trading ? "/orders?active=true" : null, "orders", { ms: 2500, all: true });
  const orders = [...active.items].reverse(); // oldest first: cook in order
  const fresh = orders.filter((o) => o.status === "PLACED" && o.payment_status === "SUCCEEDED").length;
  useTitle(fresh ? `(${fresh}) New orders` : "Restaurant");
  return (
    <Shell
      home="/restaurant"
      note="Restaurant"
      links={[
        trading
          ? { to: "/restaurant", label: "Orders", icon: "receipt", count: fresh }
          : { to: "/restaurant", label: "Application", icon: "shield" },
        ...(id
          ? ([
              { to: "/restaurant/menu", label: "Menu", icon: "menu" },
              { to: "/restaurant/page", label: "My page", icon: "store" },
            ] as const)
          : []),
        ...(trading ? ([{ to: "/restaurant/history", label: "Past orders", icon: "history" }] as const) : []),
        { to: "/restaurant/account", label: "Account", icon: "user" },
      ]}
      head={
        me?.restaurant && (
          <>
            <strong>{me.restaurant.name}</strong>
            {me.approval_status === "APPROVED" && page.data && <Trading page={page.data} reload={page.reload} />}
          </>
        )
      }
    >
      {!me && <Problem>{error}</Problem>}
      {me?.approval_status === "SUSPENDED" && (
        <p className="notice">
          Your restaurant is suspended, so customers can't order. {me.review_note} You can finish the orders you have.
        </p>
      )}
      <Routes>
        <Route
          index
          element={
            me &&
            (trading && id ? (
              <>
                {page.data && <Checklist page={page.data} />}
                <Rail id={id} orders={orders} usual={page.data?.preparation_minutes ?? 20} error={active.error} reload={active.reload} />
              </>
            ) : (
              <Apply me={me} onSent={reload} />
            ))
          }
        />
        <Route path="menu" element={id && <Menu id={id} changed={page.reload} />} />
        <Route path="page" element={page.data && <MyPage page={page.data} reload={page.reload} />} />
        <Route path="history" element={<History />} />
        <Route path="account" element={<Account role="RESTAURANT" />} />
      </Routes>
    </Shell>
  );
}

function Trading({ page, reload }: { page: Restaurant; reload: () => Promise<void> }) {
  const text = page.is_open
    ? "Taking orders"
    : page.is_accepting_orders
      ? `Closed until ${hour(page.opens_at!)}`
      : "Orders paused";
  return (
    <div className="trading">
      <span className={page.is_open ? "open" : "closed"}>{text}</span>
      <Action
        className="secondary"
        run={async () => {
          await api("RESTAURANT", `/restaurants/${page.id}`, { method: "PATCH", body: { is_accepting_orders: !page.is_accepting_orders } });
          await reload();
        }}
      >
        {page.is_accepting_orders ? "Pause orders" : "Take orders again"}
      </Action>
    </div>
  );
}

/** What is still missing before customers get a good first look. */
function Checklist({ page }: { page: Restaurant }) {
  const todo: [boolean, string, string][] = [
    [page.item_count > 0, "/restaurant/menu", "Add your first dish. Customers can't see you until you do."],
    [!!page.photo_url, "/restaurant/page", "Add a photo of your restaurant or best dish."],
    [page.cuisines.length > 0, "/restaurant/page", "Choose your cuisines, so people find you when they browse."],
  ];
  const left = todo.filter(([done]) => !done);
  return left.length ? (
    <section className="checklist">
      <h2>Finish your page</h2>
      <ul>
        {left.map(([, to, text]) => (
          <li key={text}>
            <Link to={to}>{text}</Link>
          </li>
        ))}
      </ul>
    </section>
  ) : null;
}

type Arrival = { order_id: string; arrives_in_seconds: number | null; is_here: boolean; collects_elsewhere_first: boolean };
type RailProps = { id: string; orders: Order[]; usual: number; error: string | null; reload: () => Promise<void> };

function Rail({ id, orders, usual, error, reload }: RailProps) {
  const now = useNow();
  const waiting = orders.some((o) => o.status === "READY" && o.rider_id);
  const riders = usePoll<{ arrivals: Arrival[] }>("RESTAURANT", waiting ? `/restaurants/${id}/arrivals` : null, 5000);
  const [refusing, setRefusing] = useState<Order | null>(null);
  const move = (id: string, status: string, extra?: { reason?: string; preparation_minutes?: number }) => async () => {
    await api("RESTAURANT", `/orders/${id}/status`, { body: { status, ...extra } });
    await reload();
  };
  const columns = [
    { title: "New", empty: "New paid orders appear here.", orders: orders.filter((o) => o.status === "PLACED" && o.payment_status === "SUCCEEDED") },
    { title: "Cooking", empty: "Nothing on the stove.", orders: orders.filter((o) => o.status === "ACCEPTED") },
    { title: "Ready", empty: "Finished food waits here for its rider.", orders: orders.filter((o) => o.status === "READY") },
    { title: "On the way", empty: "Nobody is out delivering.", orders: orders.filter((o) => o.status === "PICKED_UP") },
  ];
  return (
    <main className="rail">
      <Problem>{error}</Problem>
      {columns.map((c) => (
        <section key={c.title}>
          <h2>
            {c.title} <span>{c.orders.length}</span>
          </h2>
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
                    {i.options.length > 0 && <small>{i.options.map((o) => o.name).join(", ")}</small>}
                  </li>
                ))}
              </ul>
              {o.customer_note && <p className="note">{o.customer_note}</p>}
              <p className="soft">
                {o.customer_name && `${o.customer_name}, `}
                {rupees(o.subtotal)}
              </p>
              {o.status === "PLACED" && (
                <Accept usual={usual} run={(minutes) => move(o.id, "ACCEPTED", { preparation_minutes: minutes })()} />
              )}
              {o.status === "ACCEPTED" && o.ready_by && (
                <p className={now > Date.parse(o.ready_by) ? "overdue" : "soft"}>
                  {now > Date.parse(o.ready_by) ? "Late. Promised by" : "Promised by"} {clock(o.ready_by)}
                </p>
              )}
              {o.status === "ACCEPTED" && <Action run={move(o.id, "READY")}>Food is ready</Action>}
              {o.status === "READY" &&
                (o.rider_id ? (
                  <>
                    <Coming name={o.rider_name ?? "The rider"} arrival={riders.data?.arrivals.find((a) => a.order_id === o.id)} />
                    {o.uses_codes && (
                      <CodeForm
                        label={`${o.rider_name ?? "The rider"}'s pickup code`}
                        submit="Hand over"
                        run={async (code) => {
                          await api("RESTAURANT", `/orders/${o.id}/handover`, { body: { code } });
                          await reload();
                        }}
                      />
                    )}
                  </>
                ) : (
                  <p className="wait">Finding the nearest rider</p>
                ))}
              {o.status !== "PICKED_UP" && (
                <button className="quiet danger" onClick={() => setRefusing(o)}>
                  {o.status === "PLACED" ? "Decline" : "Cancel"}
                </button>
              )}
            </article>
          ))}
        </section>
      ))}
      {refusing && (
        <Refuse
          order={refusing}
          onClose={() => setRefusing(null)}
          run={(reason) => move(refusing.id, "CANCELLED", { reason })()}
        />
      )}
    </main>
  );
}

/** Counts down between reports of where the rider is. */
function Coming({ name, arrival }: { name: string; arrival?: Arrival }) {
  const now = useNow();
  const [due, setDue] = useState(0);
  const seconds = arrival?.arrives_in_seconds ?? null;
  useEffect(() => {
    if (seconds !== null) setDue(Date.now() + seconds * 1000);
  }, [arrival]);
  if (!arrival) return <p className="wait">{name} is on the way</p>;
  if (arrival.is_here) return <p className="wait here">{name} is here</p>;
  if (seconds === null) return <p className="overdue">{name} is on the way, but their signal dropped</p>;
  const left = Math.max(0, Math.ceil((Math.max(due, 0) - now) / 1000));
  return (
    <div className="coming">
      <b role="timer" aria-label={`${name} arrives in about ${Math.ceil(seconds / 60)} minutes`}>
        {left > 0 ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` : "Any moment"}
      </b>
      <span>until {name} arrives{arrival.collects_elsewhere_first && ", after another pickup"}</span>
    </div>
  );
}

function Accept({ usual, run }: { usual: number; run: (minutes: number) => Promise<void> }) {
  const [minutes, setMinutes] = useState(usual);
  const choices = [...new Set([10, 15, 20, 30, 45, 60, usual])].sort((a, b) => a - b);
  return (
    <>
      <label className="ready-in">
        Ready in
        <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
          {choices.map((m) => (
            <option key={m} value={m}>
              {m} min
            </option>
          ))}
        </select>
      </label>
      <Action run={() => run(minutes)}>Accept order</Action>
    </>
  );
}

const REFUSALS = ["A dish is sold out", "The kitchen is too busy", "We're closing", "Something else"];

function Refuse({ order, run, onClose }: { order: Order; run: (reason: string) => Promise<void>; onClose: () => void }) {
  const [why, setWhy] = useState("");
  const verb = order.status === "PLACED" ? "Decline" : "Cancel";
  return (
    <Dialog title={`${verb} order #${shortId(order.id)}?`} onClose={onClose}>
      <Form
        submit={`${verb} order`}
        run={async (v) => {
          await run(why === "Something else" ? (v.other ?? "") : why);
          onClose();
        }}
      >
        <fieldset className="reasons">
          <legend>The customer will see your reason, and their money is due back.</legend>
          {REFUSALS.map((r) => (
            <label key={r}>
              <input type="radio" name="why" value={r} required checked={why === r} onChange={() => setWhy(r)} />
              {r}
            </label>
          ))}
        </fieldset>
        {why === "Something else" && (
          <label>
            Reason
            <input name="other" maxLength={200} required autoFocus />
          </label>
        )}
      </Form>
    </Dialog>
  );
}

function PhotoPicker({ label, onPick }: { label: string; onPick: (file: File) => Promise<unknown> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <div className="photo-picker">
      <label className="secondary" aria-busy={busy}>
        <Icon name="camera" size={18} /> {busy ? "Uploading…" : label}
        <input
          type="file"
          accept="image/jpeg,image/png,image/webp"
          disabled={busy}
          onChange={async (e) => {
            const input = e.currentTarget;
            const file = input.files?.[0];
            if (!file) return;
            setBusy(true);
            setError("");
            await onPick(file).catch((e: Error) => setError(e.message));
            input.value = "";
            setBusy(false);
          }}
        />
      </label>
      <Problem>{error}</Problem>
    </div>
  );
}

function Menu({ id, changed }: { id: string; changed: () => Promise<void> }) {
  const path = `/restaurants/${id}/menu`;
  const { data, error, reload } = usePoll<{ items: MenuItem[] }>("RESTAURANT", path);
  const [open, setOpen] = useState<MenuItem | "new" | null>(null);
  const [choices, setChoices] = useState<MenuItem | null>(null);
  const [problem, setProblem] = useState("");
  const refresh = async () => {
    await Promise.all([reload(), changed()]);
  };
  const items = data?.items ?? [];
  const groups = bySection(items);
  return (
    <main className="desk">
      <header className="line">
        <h1>Menu</h1>
        <button className="primary" onClick={() => setOpen("new")}>
          Add a dish
        </button>
      </header>
      <Problem>{error ?? problem}</Problem>
      {data && !items.length && (
        <div className="nobody">
          <h3>Your menu is empty</h3>
          <p>Add your first dish. Customers can find you once something is on sale.</p>
        </div>
      )}
      {groups.map(([name, list]) => (
        <section key={name} className="panel">
          <h2>{name || (groups.length > 1 ? "No section" : "All dishes")}</h2>
          <ul className="edit-dishes">
            {list.map((i) => (
              <li key={i.id} className={i.is_available ? "" : "off"}>
                <Photo url={i.photo_url} name={i.name} />
                <div>
                  <span>
                    <FoodMark type={i.food_type} /> <strong>{i.name}</strong>
                  </span>
                  <small>{i.description}</small>
                  <span>
                    {hasSizes(i) && "From "}
                    {rupees(i.price)}
                    {i.option_groups.length > 0 && <small>, with {i.option_groups.map((g) => g.name.toLowerCase()).join(", ")}</small>}
                  </span>
                </div>
                <label className="switch">
                  <input
                    type="checkbox"
                    role="switch"
                    checked={i.is_available}
                    onChange={(e) =>
                      void api("RESTAURANT", `${path}/${i.id}`, { method: "PATCH", body: { is_available: e.target.checked } })
                        .then(() => setProblem(""), (e: Error) => setProblem(e.message))
                        .then(refresh)
                    }
                  />
                  {i.is_available ? "On sale" : "Sold out"}
                </label>
                <button className="secondary" onClick={() => setChoices(i)} aria-label={`Sizes and add-ons for ${i.name}`}>
                  Choices
                </button>
                <button className="secondary" onClick={() => setOpen(i)}>
                  Edit
                </button>
              </li>
            ))}
          </ul>
        </section>
      ))}
      {choices && <OptionsDialog path={path} dish={choices} onClose={() => setChoices(null)} onSaved={refresh} />}
      {open && (
        <DishDialog
          path={path}
          dish={open === "new" ? null : open}
          sections={groups.map(([name]) => name).filter(Boolean)}
          onClose={() => setOpen(null)}
          onSaved={refresh}
        />
      )}
    </main>
  );
}

const FOOD: [FoodType, string][] = [["VEG", "Veg"], ["EGG", "Egg"], ["NON_VEG", "Non-veg"]];

function DishDialog({
  path, dish, sections, onClose, onSaved,
}: { path: string; dish: MenuItem | null; sections: string[]; onClose: () => void; onSaved: () => Promise<void> }) {
  const [photo, setPhoto] = useState<File | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  // Kept if the dish is saved but its photo is refused, so trying again does not add it twice.
  const [id, setId] = useState(dish?.id ?? null);
  useEffect(() => {
    if (!photo) return;
    const url = URL.createObjectURL(photo);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [photo]);
  return (
    <Dialog title={dish ? "Edit dish" : "Add a dish"} onClose={onClose}>
      <Form
        submit="Save dish"
        run={async (v) => {
          const body = {
            name: v.name,
            price: v.price ? Number(v.price) : undefined,
            food_type: v.food_type,
            description: v.description || (id ? "" : undefined),
            category: v.category || (id ? "" : undefined),
          };
          const saved = await api<MenuItem>("RESTAURANT", id ? `${path}/${id}` : path, { method: id ? "PATCH" : "POST", body });
          setId(saved.id);
          if (photo) await uploadPhoto(`${path}/${saved.id}/photo`, photo);
          await onSaved();
          onClose();
        }}
      >
        <div className="with-photo">
          <span className="photo">
            {preview || dish?.photo_url ? <img src={preview ?? dish!.photo_url!} alt="" /> : <Drawn name={dish?.name ?? "new"} />}
          </span>
          <PhotoPicker label={preview || dish?.photo_url ? "Change photo" : "Add a photo"} onPick={async (file) => setPhoto(file)} />
        </div>
        <label>
          Name
          <input name="name" defaultValue={dish?.name} maxLength={200} required />
        </label>
        <fieldset className="choices">
          <legend>Type</legend>
          {FOOD.map(([value, label]) => (
            <label key={value}>
              <input type="radio" name="food_type" value={value} defaultChecked={dish?.food_type === value} required />
              <FoodMark type={value} /> {label}
            </label>
          ))}
        </fieldset>
        {dish && hasSizes(dish) ? (
          <p className="soft">Each size has its own price. Change them under Choices.</p>
        ) : (
          <label>
            Price in rupees
            <input name="price" type="number" inputMode="decimal" min="1" max="100000" step="0.01" defaultValue={dish?.price} required />
          </label>
        )}
        <label>
          Menu section
          <input name="category" list="sections" defaultValue={dish?.category ?? ""} maxLength={60} placeholder="Starters, Biryani, Drinks…" />
          <datalist id="sections">
            {sections.map((s) => (
              <option key={s} value={s} />
            ))}
          </datalist>
        </label>
        <label>
          Description
          <textarea name="description" rows={2} defaultValue={dish?.description ?? ""} maxLength={500} />
        </label>
      </Form>
      {dish && (
        <Action
          className="quiet danger"
          run={async () => {
            if (!confirm(`Remove ${dish.name} from your menu?`)) return;
            await api("RESTAURANT", `${path}/${dish.id}`, { method: "DELETE" });
            await onSaved();
            onClose();
          }}
        >
          Remove this dish
        </Action>
      )}
    </Dialog>
  );
}

function MyPage({ page, reload }: { page: Restaurant; reload: () => Promise<void> }) {
  const [cuisines, setCuisines] = useState(page.cuisines);
  const [always, setAlways] = useState(!page.opens_at);
  const [saved, setSaved] = useState(false);
  return (
    <main className="desk">
      <header className="line">
        <h1>My page</h1>
        <Link to={`/restaurants/${page.id}`}>See it as a customer</Link>
      </header>
      <section className="panel cover">
        <Photo url={page.photo_url} name={page.name} />
        <PhotoPicker
          label={page.photo_url ? "Change photo" : "Add a photo"}
          onPick={async (file) => {
            await uploadPhoto(`/restaurants/${page.id}/photo`, file);
            await reload();
          }}
        />
        <small>This is the first thing customers see. A wide photo of your best dish works well.</small>
      </section>
      <section className="panel">
        <Form
          submit="Save"
          run={async (v) => {
            setSaved(false);
            const hours = always ? { opens_at: null, closes_at: null } : { opens_at: v.opens_at, closes_at: v.closes_at };
            const body = { description: v.description, cuisines, preparation_minutes: Number(v.preparation_minutes), ...hours };
            await api("RESTAURANT", `/restaurants/${page.id}`, { method: "PATCH", body });
            await reload();
            setSaved(true);
          }}
        >
          <fieldset className="choices">
            <legend>Cuisines, up to 5</legend>
            {CUISINES.map((c) => (
              <label key={c}>
                <input
                  type="checkbox"
                  checked={cuisines.includes(c)}
                  disabled={cuisines.length >= 5 && !cuisines.includes(c)}
                  onChange={(e) => setCuisines(e.target.checked ? [...cuisines, c] : cuisines.filter((x) => x !== c))}
                />
                {c}
              </label>
            ))}
          </fieldset>
          <label>
            About your food
            <textarea name="description" rows={2} defaultValue={page.description ?? ""} maxLength={500} />
          </label>
          <label>
            Minutes you usually need to cook an order
            <input name="preparation_minutes" type="number" min={1} max={180} defaultValue={page.preparation_minutes} required />
            <small>Used to tell customers when to expect food. You can change it for each order.</small>
          </label>
          <label className="switch">
            <input type="checkbox" checked={always} onChange={(e) => setAlways(e.target.checked)} />
            Open around the clock
          </label>
          {!always && (
            <div className="row">
              <label>
                Opens
                <input name="opens_at" type="time" defaultValue={page.opens_at?.slice(0, 5) ?? "10:00"} required />
              </label>
              <label>
                Closes
                <input name="closes_at" type="time" defaultValue={page.closes_at?.slice(0, 5) ?? "22:00"} required />
              </label>
            </div>
          )}
        </Form>
        {saved && <p role="status">Saved.</p>}
      </section>
      <section className="panel">
        <h2>{page.name}</h2>
        <p>{page.address}</p>
        <small>We checked your name, address and licence. To change them, contact support.</small>
      </section>
    </main>
  );
}

function History() {
  const pages = usePages<Order>("RESTAURANT", "/orders?active=false", "orders", { ms: 15_000 });
  return (
    <main className="desk">
      <h1>Past orders</h1>
      <Problem>{pages.error}</Problem>
      {pages.first !== null && !pages.items.length && <p>Finished orders are kept here.</p>}
      {pages.items.length > 0 && (
        <div className="scroll panel">
          <table>
            <thead>
              <tr>
                <th>Order</th>
                <th>Time</th>
                <th>Dishes</th>
                <th>Status</th>
                <th>Food</th>
              </tr>
            </thead>
            <tbody>
              {pages.items.map((o) => (
                <tr key={o.id}>
                  <td>#{shortId(o.id)}</td>
                  <td>{dayAndTime(o.created_at)}</td>
                  <td>{o.items.map(dishText).join(", ")}</td>
                  <td>
                    <Pill status={o.status} />
                    {o.cancellation_reason && <small>{o.cancellation_reason}</small>}
                  </td>
                  <td>{rupees(o.subtotal)}</td>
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
