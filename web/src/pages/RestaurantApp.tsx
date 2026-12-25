import { useEffect, useState } from "react";
import { Link, Route, Routes } from "react-router";
import { api, type FoodType, type Me, type MenuItem, type Order, type Restaurant, uploadPhoto, usePoll } from "../api";
import { Drawn, Photo } from "../art";
import {
  Action, bySection, clock, dayAndTime, Dialog, dishText, FoodMark, Form, hour, Icon, Pill, Problem, rupees, Shell, shortId, since, useNow, useTitle,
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
  const active = usePoll<{ orders: Order[] }>("RESTAURANT", trading ? "/orders?active=true&limit=100" : null, 2500);
  const orders = [...(active.data?.orders ?? [])].reverse(); // oldest first: cook in order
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
            (trading ? (
              <>
                {page.data && <Checklist page={page.data} />}
                <Rail orders={orders} error={active.error} reload={active.reload} />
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

function Rail({ orders, error, reload }: { orders: Order[]; error: string | null; reload: () => Promise<void> }) {
  const now = useNow();
  const move = (id: string, status: string, reason?: string) => async () => {
    await api("RESTAURANT", `/orders/${id}/status`, { body: { status, reason } });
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
            price: Number(v.price),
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
        <label>
          Price in rupees
          <input name="price" type="number" inputMode="decimal" min="1" max="100000" step="0.01" defaultValue={dish?.price} required />
        </label>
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
            const body = { description: v.description, cuisines, ...hours };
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
  const { data, error } = usePoll<{ orders: Order[] }>("RESTAURANT", "/orders?active=false&limit=100", 15_000);
  return (
    <main className="desk">
      <h1>Past orders</h1>
      <Problem>{error}</Problem>
      {data?.orders.length === 0 && <p>Finished orders are kept here.</p>}
      {!!data?.orders.length && (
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
              {data.orders.map((o) => (
                <tr key={o.id}>
                  <td>#{shortId(o.id)}</td>
                  <td>{dayAndTime(o.created_at)}</td>
                  <td>{o.items.map(dishText).join(", ")}</td>
                  <td>
                    <Pill status={o.status} />
                  </td>
                  <td>{rupees(o.subtotal)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </main>
  );
}
