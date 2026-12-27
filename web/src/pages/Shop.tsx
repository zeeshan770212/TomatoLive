import { type FormEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate, useParams, useSearchParams } from "react-router";
import { type Address, api, type MenuItem, type Order, type Quote, type Restaurant, usePages, usePoll } from "../api";
import { hasSizes, pick, type Picked, sameLine } from "../basket";
import { Photo, Table } from "../art";
import { StoreProvider, useStore } from "../store";
import { Action, BillRows, bySection, FoodMark, hour, Icon, km, metres, More, Problem, rupees, Stepper, useTitle } from "../ui";
import { Account } from "./Account";
import { ChooseDialog } from "./Choices";
import { Welcome } from "./Doors";
import { HEADLINE } from "./Orders";
import { AddressChoices, AddressDialog, PlacePicker, SavedAddresses } from "./Places";

const REACH_M = 8000; // DELIVERY_MAX_DISTANCE_M

export function Shop() {
  return (
    <StoreProvider>
      <Frame />
    </StoreProvider>
  );
}

function Frame() {
  const { picking } = useStore();
  const { pathname } = useLocation();
  useEffect(() => {
    window.scrollTo({ top: 0, behavior: "instant" });
  }, [pathname]);
  return (
    <div className="site">
      <Navbar />
      <Outlet />
      <Footer />
      {picking && <PlacePicker />}
    </div>
  );
}

function SearchBox({ big }: { big?: boolean }) {
  const go = useNavigate();
  const { pathname } = useLocation();
  const [params] = useSearchParams();
  const q = pathname === "/restaurants" ? (params.get("q") ?? "") : "";
  const search = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const text = String(new FormData(e.currentTarget).get("q")).trim();
    go(text ? `/restaurants?q=${encodeURIComponent(text)}` : "/restaurants");
  };
  return (
    <form className={big ? "search big" : "search"} role="search" onSubmit={search}>
      <Icon name="search" />
      <input key={q} name="q" type="search" defaultValue={q} maxLength={100} aria-label="Search restaurants and dishes" placeholder="Search for a dish or restaurant" />
      {big && <button className="primary">Search</button>}
    </form>
  );
}

function Navbar() {
  const { place, setPicking, count, session, me } = useStore();
  const { pathname } = useLocation();
  return (
    <header className="navbar">
      <div>
        <Link to="/" className="logo" aria-label="Tomato Live home">
          <img src="/favicon.svg" alt="" width="32" height="32" />
          <span>Tomato Live</span>
        </Link>
        <button className="where" onClick={() => setPicking(true)}>
          <Icon name="pin" />
          <span>
            <b>{place?.label ?? "Choose your area"}</b>
            {place && <small>{place.address}</small>}
          </span>
          <Icon name="down" size={16} />
        </button>
        {pathname !== "/" && <SearchBox />}
        <nav aria-label="Main">
          <NavLink to="/restaurants" end className="wide-only">
            Restaurants
          </NavLink>
          {session === "in" ? (
            <>
              <NavLink to="/orders">
                <Icon name="receipt" />
                <span>Orders</span>
              </NavLink>
              <NavLink to="/account" aria-label="Your account">
                <Icon name="user" />
                <span className="who">{me?.name?.split(" ")[0] ?? "Account"}</span>
              </NavLink>
            </>
          ) : (
            <NavLink to="/login">
              <Icon name="user" />
              <span>Sign in</span>
            </NavLink>
          )}
          <NavLink to="/checkout" className="to-cart" aria-label={`Basket, ${count} ${count === 1 ? "item" : "items"}`}>
            <Icon name="bag" />
            <span>Basket</span>
            {count > 0 && <b>{count}</b>}
          </NavLink>
        </nav>
      </div>
    </header>
  );
}

function Footer() {
  return (
    <footer className="footer">
      <div>
        <section>
          <strong>Tomato Live</strong>
          <p>Food from Hyderabad's kitchens, with a rider you can follow to your door.</p>
        </section>
        <nav aria-label="Order food">
          <h2>Order food</h2>
          <Link to="/restaurants">All restaurants</Link>
          <Link to="/orders">Your orders</Link>
          <Link to="/account">Your account</Link>
        </nav>
        <nav aria-label="Work with us">
          <h2>Work with us</h2>
          <Link to="/restaurant?join">Add your restaurant</Link>
          <Link to="/rider?join">Become a rider</Link>
        </nav>
        <nav aria-label="Sign in">
          <h2>Sign in</h2>
          <Link to="/login">Customer</Link>
          <Link to="/restaurant">Restaurant</Link>
          <Link to="/rider">Rider</Link>
          <Link to="/ops">Staff</Link>
        </nav>
      </div>
    </footer>
  );
}

const near = (place: { lat: number; lng: number } | null) => (place ? `?lat=${place.lat}&lng=${place.lng}` : "");

export function Home() {
  const { place, setPicking, session } = useStore();
  const { data, error } = usePoll<{ restaurants: Restaurant[]; has_more: boolean }>("CUSTOMER", `/restaurants${near(place)}`);
  const live = usePoll<{ orders: Order[] }>("CUSTOMER", session === "in" ? "/orders?active=true" : null, 8000);
  const list = data?.restaurants ?? [];
  const cuisines = useMemo(() => {
    const seen = new Map<string, Restaurant>();
    for (const r of list) for (const c of r.cuisines) if (!seen.get(c)?.photo_url) seen.set(c, r);
    return [...seen].slice(0, 12);
  }, [data]);
  useTitle("Food delivery in Hyderabad");
  return (
    <main>
      <section className="hero">
        <div>
          <h1>Hyderabad's food, at your door</h1>
          <p>Order from restaurants near you and watch your rider arrive on the map.</p>
          <SearchBox big />
          {!place && (
            <button className="link" onClick={() => setPicking(true)}>
              Choose your area to see who delivers to you
            </button>
          )}
        </div>
        <Table />
      </section>
      {!!live.data?.orders.length && (
        <section className="band live" aria-label="Orders on their way">
          {live.data.orders.map((o) => (
            <Link key={o.id} to={`/orders/${o.id}`}>
              <Photo url={o.restaurant.photo_url} name={o.restaurant.name} />
              <span>
                <strong>{o.payment_status === "PENDING" ? "Payment needed" : HEADLINE[o.status]}</strong>
                <small>{o.restaurant.name}</small>
              </span>
              <b>{o.payment_status === "PENDING" ? "Pay now" : "Track"}</b>
            </Link>
          ))}
        </section>
      )}
      {cuisines.length > 1 && (
        <section className="band">
          <h2>What are you craving?</h2>
          <ul className="cravings">
            {cuisines.map(([name, r]) => (
              <li key={name}>
                <Link to={`/restaurants?cuisine=${encodeURIComponent(name)}`}>
                  <Photo url={r.photo_url} name={name} />
                  {name}
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section className="band">
        <header className="line">
          <h2>{place ? `Restaurants delivering to ${place.label === "Current location" ? "you" : place.label}` : "Restaurants in Hyderabad"}</h2>
          {list.length > 8 && <Link to="/restaurants">{data?.has_more ? "See all" : `See all ${list.length}`}</Link>}
        </header>
        <Problem>{error}</Problem>
        {data && !list.length ? (
          <Nobody>
            {place ? (
              <button className="secondary" onClick={() => setPicking(true)}>
                Try another area
              </button>
            ) : null}
          </Nobody>
        ) : (
          <Cards list={list.slice(0, 8)} loading={!data && !error} />
        )}
      </section>
      <section className="join">
        <div>
          <Icon name="store" size={34} />
          <strong>Own a restaurant?</strong>
          <p>Put your menu in front of people nearby. We bring the riders.</p>
          <p className="row">
            <Link className="primary" to="/restaurant?join">
              Add your restaurant
            </Link>
            <Link to="/restaurant">Restaurant sign-in</Link>
          </p>
        </div>
        <div>
          <Icon name="bike" size={34} />
          <strong>Have a bike or scooter?</strong>
          <p>Deliver when it suits you. The nearest orders come to you.</p>
          <p className="row">
            <Link className="primary" to="/rider?join">
              Become a rider
            </Link>
            <Link to="/rider">Rider sign-in</Link>
          </p>
        </div>
      </section>
    </main>
  );
}

function Nobody({ children }: { children?: ReactNode }) {
  return (
    <div className="nobody">
      <h3>No restaurants here yet</h3>
      <p>Restaurants appear as soon as they join and we've checked their food licence.</p>
      <div className="row">
        {children}
        <Link className="primary" to="/restaurant?join">
          Add your restaurant
        </Link>
      </div>
    </div>
  );
}

function Cards({ list, loading }: { list: Restaurant[]; loading?: boolean }) {
  return (
    <ul className="cards-food" aria-busy={loading}>
      {loading && Array.from({ length: 4 }, (_, i) => <li key={i} className="ghost" />)}
      {list.map((r) => (
        <li key={r.id} className={r.is_open ? "" : "shut"}>
          <Link to={`/restaurants/${r.id}`}>
            <Photo url={r.photo_url} name={r.name} />
            {!r.is_open && <em>{closedNote(r)}</em>}
            <strong>{r.name}</strong>
            <span className="facts-line">
              {r.price_from !== null && <span>From {rupees(r.price_from)}</span>}
              {r.delivery_minutes !== null && r.is_open && <span>{r.delivery_minutes} min</span>}
              {r.distance_m !== null && <span>{km(r.distance_m)} away</span>}
              {r.delivery_fee !== null && <span>{r.delivery_fee ? `${rupees(r.delivery_fee)} delivery` : "Free delivery"}</span>}
              {r.pure_veg && <span className="veg">Pure veg</span>}
            </span>
            <span className="cuisines">{r.cuisines.join(", ") || r.address}</span>
            {r.matching_dishes.length > 0 && <span className="matches">{r.matching_dishes.join(", ")}</span>}
          </Link>
        </li>
      ))}
    </ul>
  );
}

const closedNote = (r: Restaurant) =>
  r.is_accepting_orders && r.opens_at ? `Opens at ${hour(r.opens_at)}` : "Not taking orders right now";

const SORTS = { nearest: "Nearest", price: "Lowest price", name: "Name" };

export function Restaurants() {
  const { place, setPicking } = useStore();
  const [params, setParams] = useSearchParams();
  const q = params.get("q") ?? "";
  const cuisine = params.get("cuisine") ?? "";
  const sort = (params.get("sort") ?? "nearest") as keyof typeof SORTS;
  const open = !!params.get("open");
  const veg = !!params.get("veg");
  const query = new URLSearchParams({
    sort,
    ...(q && { q }),
    ...(cuisine && { cuisine }),
    ...(open && { open_only: "true" }),
    ...(veg && { pure_veg: "true" }),
    ...(place && { lat: String(place.lat), lng: String(place.lng) }),
  });
  const pages = usePages<Restaurant, { cuisines: string[] }>("CUSTOMER", `/restaurants?${query}`, "restaurants");
  // Kept while another filter loads, so the chips do not jump about.
  const [cuisines, setCuisines] = useState<string[]>([]);
  const offered = pages.first?.cuisines;
  useEffect(() => {
    if (offered) setCuisines(offered);
  }, [offered]);
  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  };
  const title = q ? `Results for “${q}”` : cuisine || (place ? `Delivering to ${place.label}` : "All restaurants");
  useTitle(title);
  const filtered = !!cuisine || open || veg;
  const none = pages.first !== null && !pages.items.length;
  return (
    <main className="band results">
      <h1>{title}</h1>
      <div className="filters">
        {(["open", "veg"] as const).map((key) => (
          <button key={key} className="chip" aria-pressed={!!params.get(key)} onClick={() => set(key, params.get(key) ? "" : "1")}>
            {key === "open" ? "Open now" : "Pure veg"}
          </button>
        ))}
        <label className="chip">
          Sort by
          <select value={sort} onChange={(e) => set("sort", e.target.value)}>
            {Object.entries(SORTS).map(([value, label]) => (
              <option key={value} value={value}>
                {value === "nearest" && !place ? "Our order" : label}
              </option>
            ))}
          </select>
        </label>
        {cuisines.map((c) => (
          <button key={c} className="chip" aria-pressed={c === cuisine} onClick={() => set("cuisine", c === cuisine ? "" : c)}>
            {c}
          </button>
        ))}
      </div>
      <Problem>{pages.error}</Problem>
      {none && !q && !filtered && (
        <Nobody>
          {place && (
            <button className="secondary" onClick={() => setPicking(true)}>
              Try another area
            </button>
          )}
        </Nobody>
      )}
      {none && (q || filtered) && (
        <div className="nobody">
          <h3>Nothing matches that</h3>
          <p>Try a shorter word, or take a filter off.</p>
          <Link className="secondary" to="/restaurants">
            Show all restaurants
          </Link>
        </div>
      )}
      <Cards list={pages.items} loading={pages.first === null && !pages.error} />
      <More list={pages} />
    </main>
  );
}

export function RestaurantPage() {
  const { id = "" } = useParams();
  const { place, cart, put } = useStore();
  const about = usePoll<Restaurant>("CUSTOMER", `/restaurants/${id}`, 30_000);
  const menu = usePoll<{ items: MenuItem[] }>("CUSTOMER", `/restaurants/${id}/menu`);
  const [veg, setVeg] = useState(false);
  const [q, setQ] = useState("");
  const [choosing, setChoosing] = useState<MenuItem | null>(null);
  const r = about.data;
  useTitle(r?.name ?? "Menu");
  if (!r)
    return (
      <main className="band results">
        {about.error ? (
          <div className="nobody">
            <h1>We can't show this restaurant</h1>
            <p>{about.error}</p>
            <Link className="primary" to="/restaurants">
              See other restaurants
            </Link>
          </div>
        ) : (
          <div className="ghost tall" />
        )}
      </main>
    );
  const items = menu.data?.items ?? [];
  const shown = items.filter(
    (i) => (!veg || i.food_type === "VEG") && `${i.name} ${i.description ?? ""}`.toLowerCase().includes(q.trim().toLowerCase()),
  );
  const groups = bySection(shown);
  const heading = (name: string) => name || (groups.length > 1 ? "More dishes" : "Menu");
  const far = place && metres(place, r) > REACH_M;
  const picked = (cart?.restaurant.id === id ? cart.lines : []).flatMap((l) => pick(l, items) ?? []);
  const total = worth(picked);
  const count = picked.reduce((sum, p) => sum + p.line.count, 0);
  const inBasket = (item: string) => picked.reduce((sum, p) => sum + (p.item.id === item ? p.line.count : 0), 0);
  return (
    <main className="eatery">
      <header>
        <Photo url={r.photo_url} name={r.name} />
        <div>
          <h1>{r.name}</h1>
          {r.cuisines.length > 0 && <p>{r.cuisines.join(", ")}</p>}
          <p className="soft">{r.address}</p>
          {r.description && <p>{r.description}</p>}
          <p className="facts-line">
            <span className={r.is_open ? "open" : "closed"}>
              {r.is_open ? (r.closes_at ? `Open until ${hour(r.closes_at)}` : "Open now") : closedNote(r)}
            </span>
            <span>Cooks in about {r.preparation_minutes} min</span>
            {place && <span>{km(metres(place, r))} from {place.label}</span>}
            {r.pure_veg && <span className="veg">Pure veg</span>}
          </p>
        </div>
      </header>
      {far && <p className="notice">{r.name} doesn't deliver as far as {place.label}. You can still look at the menu.</p>}
      <div className="menu-grid">
        <nav className="sections" aria-label="Menu sections">
          {groups.length > 1 && groups.map(([name, list], n) => (
            <a key={name} href={`#section-${n}`}>
              {heading(name)} <small>{list.length}</small>
            </a>
          ))}
        </nav>
        <div>
          <div className="filters">
            <label className="search">
              <Icon name="search" />
              <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search this menu" aria-label="Search this menu" />
            </label>
            {items.some((i) => i.food_type === "VEG") && (
              <button className="chip" aria-pressed={veg} onClick={() => setVeg(!veg)}>
                <FoodMark type="VEG" /> Veg only
              </button>
            )}
          </div>
          <Problem>{menu.error}</Problem>
          {menu.data && !shown.length && <p className="soft">{items.length ? "No dish matches that." : "Nothing is on sale right now."}</p>}
          {groups.map(([name, list], n) => (
            <section key={name} id={`section-${n}`}>
              <h2>{heading(name)}</h2>
              <ul className="dishes">
                {list.map((i) => (
                  <li key={i.id} className={i.photo_url ? "" : "plain"}>
                    <div>
                      <FoodMark type={i.food_type} />
                      <strong>{i.name}</strong>
                      <b>
                        {hasSizes(i) && "From "}
                        {rupees(i.price)}
                      </b>
                      {i.description && <p>{i.description}</p>}
                    </div>
                    <div className="pick">
                      {i.photo_url && <Photo url={i.photo_url} name={i.name} />}
                      {r.is_open && !far &&
                        (i.option_groups.length ? (
                          <>
                            <button type="button" className="add" onClick={() => setChoosing(i)} aria-label={`Choose and add ${i.name}`}>
                              Add
                            </button>
                            <small>{inBasket(i.id) ? `${inBasket(i.id)} in your basket` : "Choices available"}</small>
                          </>
                        ) : (
                          <Stepper name={i.name} count={inBasket(i.id)} change={(to) => put(r, i.id, to)} />
                        ))}
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
        <aside className="basket">
          <h2>Your basket</h2>
          {count ? (
            <>
              <Lines picked={picked} change={(p, to) => put(r, p.item.id, to, p.line.options)} />
              <p className="sum">
                <span>Food</span>
                <strong>{rupees(total)}</strong>
              </p>
              <small>Delivery and GST are added at checkout.</small>
              <Link className="primary" to="/checkout">
                Go to checkout
              </Link>
            </>
          ) : (
            <p className="soft">Add something tasty to get started.</p>
          )}
        </aside>
      </div>
      {count > 0 && (
        <Link className="primary cart-bar" to="/checkout">
          <span>
            {count} {count === 1 ? "item" : "items"}, {rupees(total)}
          </span>
          <span>Go to checkout</span>
        </Link>
      )}
      {choosing && (
        <ChooseDialog
          dish={choosing}
          onClose={() => setChoosing(null)}
          onAdd={(options) => {
            const had = picked.find((p) => p.item.id === choosing.id && sameLine(p.line, choosing.id, options))?.line.count ?? 0;
            put(r, choosing.id, Math.min(20, had + 1), options);
            setChoosing(null);
          }}
        />
      )}
    </main>
  );
}

const worth = (picked: Picked[]) => picked.reduce((sum, p) => sum + p.price * p.line.count, 0);

function Lines({ picked, change }: { picked: Picked[]; change: (line: Picked, to: number) => void }) {
  return (
    <ul className="lines">
      {picked.map((p) => (
        <li key={[p.item.id, ...p.line.options].join()}>
          <span>
            <FoodMark type={p.item.food_type} /> {p.item.name}
            {p.names.length > 0 && <small>{p.names.join(", ")}</small>}
          </span>
          <Stepper name={[p.item.name, ...p.names].join(", ")} count={p.line.count} change={(to) => change(p, to)} />
          <span>{rupees(p.price * p.line.count)}</span>
        </li>
      ))}
    </ul>
  );
}

export function NotFound() {
  useTitle("Page not found");
  return (
    <main className="band results">
      <div className="nobody">
        <h1>We can't find that page</h1>
        <p>The address may be mistyped, or the page has moved.</p>
        <Link className="primary" to="/restaurants">
          Find a restaurant
        </Link>
      </div>
    </main>
  );
}

export function Checkout() {
  const { cart, session, me } = useStore();
  useTitle("Checkout");
  if (!cart)
    return (
      <main className="band results">
        <div className="nobody">
          <h1>Your basket is empty</h1>
          <p>Good food is a few taps away.</p>
          <Link className="primary" to="/restaurants">
            Find a restaurant
          </Link>
        </div>
      </main>
    );
  if (me && !me.name)
    return (
      <main className="band signin">
        <Welcome />
      </main>
    );
  return session === "loading" ? <main className="band results" aria-busy="true" /> : <CheckoutForm key={cart.restaurant.id} />;
}

function CheckoutForm() {
  const go = useNavigate();
  const store = useStore();
  const cart = store.cart!;
  const { id, name } = cart.restaurant;
  const about = usePoll<Restaurant>("CUSTOMER", `/restaurants/${id}`, 20_000);
  const menu = usePoll<{ items: MenuItem[] }>("CUSTOMER", `/restaurants/${id}/menu`);
  const [adding, setAdding] = useState(false);
  const [note, setNote] = useState("");
  // One key per basket: pressing the button again after a lost reply cannot order twice.
  const key = useRef({ basket: "", value: "" });
  const lines = cart.lines.flatMap((l) => pick(l, menu.data?.items ?? []) ?? []);
  const gone = menu.data ? cart.lines.length - lines.length : 0;
  const signedIn = store.session === "in";
  const r = about.data;
  const reachable = (a: Address) => !r || metres(r, a) <= REACH_M;
  const address = store.addresses?.find((a) => a.id === store.place?.id && reachable(a)) ?? null;

  const [coupon, setCoupon] = useState("");
  const basket = {
    restaurant_id: id,
    items: lines.map((p) => ({ menu_item_id: p.item.id, quantity: p.line.count, option_ids: p.line.options })),
    delivery_address: address && { address: address.address, lat: address.lat, lng: address.lng },
  };
  const ready = signedIn && !!address && lines.length > 0 && !!r?.is_open;
  const bill = useQuote(ready ? JSON.stringify({ ...basket, coupon_code: coupon || undefined }) : null);

  const order = async () => {
    const body = {
      ...basket,
      customer_note: note.trim() || undefined,
      coupon_code: bill.quote!.coupon_code ?? undefined,
      expected_total: bill.quote!.total,
    };
    const contents = JSON.stringify(body);
    if (key.current.basket !== contents)
      key.current = { basket: contents, value: crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}` };
    const created = await api<Order>("CUSTOMER", "/orders", { body, headers: { "Idempotency-Key": key.current.value } }).catch((e: Error) => {
      bill.again(); // a price or coupon may have changed since the bill was shown
      void menu.reload();
      throw e;
    });
    // Paid for on its own page, so that closing the payment window or the tab loses nothing.
    go(`/orders/${created.id}`, { replace: true, state: { pay: true } });
    store.setCart(null);
  };

  return (
    <main className="band checkout">
      <div>
        <h1>Checkout</h1>
        {r && !r.is_open && <p className="notice">{name} isn't taking orders right now. Your basket will wait for you.</p>}
        {gone > 0 && (
          <p className="notice">
            {gone === 1 ? "One dish is" : `${gone} dishes are`} no longer on sale, so we left {gone === 1 ? "it" : "them"} out.
          </p>
        )}
        <section>
          <h2>Delivery address</h2>
          {!signedIn ? (
            <>
              <p>Sign in so we can bring your food and show you where it is.</p>
              <Link className="primary" to="/login?next=/checkout">
                Sign in to continue
              </Link>
            </>
          ) : (
            <>
              <AddressChoices list={store.addresses ?? []} chosen={address?.id} choose={store.setPlace} from={r ?? undefined} reach={REACH_M} />
              <button className="secondary" onClick={() => setAdding(true)}>
                Add an address
              </button>
            </>
          )}
        </section>
        <section>
          <h2>Note for the kitchen</h2>
          <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} aria-label="Note for the kitchen" placeholder="Less spicy, no onions…" />
        </section>
      </div>
      <aside className="basket">
        <h2>
          <Link to={`/restaurants/${id}`}>{name}</Link>
        </h2>
        <Problem>{menu.error ?? (r ? null : about.error)}</Problem>
        <Lines picked={lines} change={(p, to) => store.put(cart.restaurant, p.item.id, to, p.line.options)} />
        {signedIn && <CouponBox code={coupon} choose={setCoupon} problem={bill.quote?.coupon_problem} />}
        {bill.quote ? (
          <BillRows bill={bill.quote} label="To pay" />
        ) : (
          <>
            <p className="sum">
              <span>Food</span>
              <strong>{rupees(worth(lines))}</strong>
            </p>
            <small>{ready && !bill.error ? "Adding delivery and GST…" : "Delivery and GST are added once we know your address."}</small>
          </>
        )}
        <Problem>{bill.error}</Problem>
        {(bill.error || ((menu.error || about.error) && !ready)) && (
          <button
            className="secondary"
            onClick={() => {
              void about.reload();
              void menu.reload();
              bill.again();
            }}
          >
            Try again
          </button>
        )}
        {signedIn && (
          <Action run={order} disabled={!ready || !bill.quote || bill.stale}>
            {!address ? "Choose an address to order" : bill.quote ? `Pay ${rupees(bill.quote.total)} and order` : "Pay and order"}
          </Action>
        )}
        <small>Payments are in test mode. No money is taken.</small>
      </aside>
      {adding && (
        <AddressDialog
          start={null}
          onClose={() => setAdding(false)}
          onSaved={async (a) => {
            await store.reloadAddresses();
            setAdding(false);
            if (!reachable(a)) throw new Error("That address is too far from this restaurant.");
            store.setPlace(a);
          }}
        />
      )}
    </main>
  );
}

/** The server's own bill for this basket. While a new one is on its way the old one is `stale`. */
function useQuote(basket: string | null) {
  const [got, setGot] = useState<{ basket: string; quote: Quote | null; error: string } | null>(null);
  const [turn, setTurn] = useState(0);
  useEffect(() => {
    if (!basket) return setGot(null);
    let current = true;
    const timer = setTimeout(() => {
      api<Quote>("CUSTOMER", "/orders/quote", { body: JSON.parse(basket) as object }).then(
        (quote) => current && setGot({ basket, quote, error: "" }),
        (e: Error) => current && setGot({ basket, quote: null, error: e.message }),
      );
    }, 200);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [basket, turn]);
  return { quote: got?.quote ?? null, error: got?.error, stale: got?.basket !== basket, again: () => setTurn((t) => t + 1) };
}

type Offers = { coupons: { code: string; title: string; condition: string | null }[] };

function CouponBox({ code, choose, problem }: { code: string; choose: (code: string) => void; problem?: string | null }) {
  const { data } = usePoll<Offers>("CUSTOMER", "/coupons", 60_000);
  if (code)
    return (
      <div className="coupon">
        <p>
          <Icon name="tag" size={18} /> <strong>{code}</strong>
          <button type="button" className="quiet" onClick={() => choose("")}>
            Remove
          </button>
        </p>
        <Problem>{problem}</Problem>
      </div>
    );
  return (
    <div className="coupon">
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          choose(String(new FormData(e.currentTarget).get("code")).trim().toUpperCase());
        }}
      >
        <input name="code" aria-label="Coupon code" placeholder="Coupon code" maxLength={20} pattern="\s*[A-Za-z0-9]+\s*" title="Letters and numbers only" required />
        <button className="secondary">Apply</button>
      </form>
      {!!data?.coupons.length && (
        <ul>
          {data.coupons.map((c) => (
            <li key={c.code}>
              <button type="button" onClick={() => choose(c.code)}>
                <b>{c.code}</b>
                <span>
                  {c.title}
                  {c.condition && <small>{c.condition}</small>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function CustomerAccount() {
  useTitle("Your account");
  const { reloadMe } = useStore();
  return (
    <Account role="CUSTOMER" onSaved={reloadMe}>
      <SavedAddresses />
    </Account>
  );
}
