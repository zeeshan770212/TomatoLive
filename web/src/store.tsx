import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { type Address, api, type Point, type SessionState, usePoll, useSession } from "./api";

/** Where to deliver: an area picked while browsing, or a saved address (which has an id). */
export type Place = Point & { id?: string; label: string; address: string };
type Cart = { restaurant: { id: string; name: string }; items: Record<string, number> };

type Store = {
  session: SessionState;
  place: Place | null;
  setPlace: (place: Place | null) => void;
  picking: boolean;
  setPicking: (open: boolean) => void;
  addresses: Address[] | null;
  reloadAddresses: () => Promise<void>;
  cart: Cart | null;
  setCart: (cart: Cart | null) => void;
  /** Returns false if the basket holds another restaurant's food and the customer keeps it. */
  put: (restaurant: Cart["restaurant"], item: string, count: number) => boolean;
  count: number;
};

const Context = createContext<Store>(null!);
export const useStore = () => useContext(Context);
const PLACE = "tomato-live:place";
const CART = "tomato-live:cart";

function saved<T>(key: string): T | null {
  try {
    return JSON.parse(localStorage.getItem(key) ?? "null") as T | null;
  } catch {
    return null;
  }
}
const keep = (key: string, value: unknown) =>
  value ? localStorage.setItem(key, JSON.stringify(value)) : localStorage.removeItem(key);

export function StoreProvider({ children }: { children: ReactNode }) {
  const session = useSession("CUSTOMER");
  const [place, placeNow] = useState(() => saved<Place>(PLACE));
  const [cart, cartNow] = useState(() => saved<Cart>(CART));
  const [picking, setPicking] = useState(false);
  const list = usePoll<{ addresses: Address[] }>("CUSTOMER", session === "in" ? "/customer/addresses" : null);
  const addresses = session === "in" ? (list.data?.addresses ?? null) : null;

  const setPlace = useCallback((next: Place | null) => {
    keep(PLACE, next);
    placeNow(next);
  }, []);
  const setCart = useCallback((next: Cart | null) => {
    keep(CART, next);
    cartNow(next);
  }, []);
  useEffect(() => {
    const other = (e: StorageEvent) => {
      if (e.key === CART) cartNow(saved<Cart>(CART));
      if (e.key === PLACE) placeNow(saved<Place>(PLACE));
    };
    window.addEventListener("storage", other);
    return () => window.removeEventListener("storage", other);
  }, []);
  // A saved address belongs to the account, so it must not outlive the session on a shared computer.
  useEffect(() => {
    if (session === "out" && place?.id) setPlace(null);
    if (!addresses) return;
    const current = place?.id ? addresses.find((a) => a.id === place.id) : undefined;
    if (place?.id && !current) setPlace(null);
    else if (current && current.address !== place?.address) setPlace(current);
    else if (!place && addresses[0]) setPlace(addresses[0]);
  }, [session, addresses, place, setPlace]);

  const put = useCallback(
    (restaurant: Cart["restaurant"], item: string, count: number) => {
      const same = cart?.restaurant.id === restaurant.id;
      if (cart && !same && !confirm(`Your basket has food from ${cart.restaurant.name}. Start a new one with ${restaurant.name}?`))
        return false;
      const items = { ...(same ? cart!.items : {}), [item]: count };
      if (!count) delete items[item];
      setCart(Object.keys(items).length ? { restaurant: { id: restaurant.id, name: restaurant.name }, items } : null);
      return true;
    },
    [cart, setCart],
  );

  const value = useMemo<Store>(
    () => ({
      session, place, setPlace, picking, setPicking, addresses, reloadAddresses: list.reload, cart, setCart, put,
      count: Object.values(cart?.items ?? {}).reduce((a, b) => a + b, 0),
    }),
    [session, place, setPlace, picking, addresses, list.reload, cart, setCart, put],
  );
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export const saveAddress = (body: object, id?: string) =>
  api<Address>("CUSTOMER", `/customer/addresses${id ? `/${id}` : ""}`, { method: id ? "PUT" : "POST", body });
