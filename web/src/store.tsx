import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { type Line, sameLine } from "./basket";
import { type Address, api, type Me, type Point, type SessionState, signedInSomewhere, usePoll, useSession } from "./api";

/** Where to deliver: an area picked while browsing, or a saved address (which has an id). */
export type Place = Point & { id?: string; label: string; address: string };
type Cart = { restaurant: { id: string; name: string }; lines: Line[] };

type Store = {
  session: SessionState;
  me: Me | null;
  reloadMe: () => Promise<void>;
  place: Place | null;
  setPlace: (place: Place | null) => void;
  picking: boolean;
  setPicking: (open: boolean) => void;
  addresses: Address[] | null;
  reloadAddresses: () => Promise<void>;
  cart: Cart | null;
  setCart: (cart: Cart | null) => void;
  /** Returns false if the basket holds another restaurant's food and the customer keeps it. */
  put: (restaurant: Cart["restaurant"], item: string, count: number, options?: string[]) => boolean;
  count: number;
};

const Context = createContext<Store>(null!);
export const useStore = () => useContext(Context);
const PLACE = "tomato-live:place";
const CART = "tomato-live:basket";
localStorage.removeItem("tomato-live:cart"); // an earlier shape, without choices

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
  const account = usePoll<Me>("CUSTOMER", session === "in" ? "/auth/me" : null);
  const me = session === "in" ? account.data : null;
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
  // Fits the place to the account's addresses. Another tab may know of a newer address than this
  // one, so these corrections stay in this tab: if they were stored, two tabs could undo each
  // other's choice for ever. Only what the customer picks is stored.
  const reloadAddresses = list.reload;
  const looked = useRef("");
  useEffect(() => {
    if (session === "out" && place?.id) {
      placeNow(null);
      // A saved address must not outlive the session on a shared computer.
      if (!signedInSomewhere("CUSTOMER")) keep(PLACE, null);
    }
    if (!addresses) return;
    const current = place?.id ? addresses.find((a) => a.id === place.id) : undefined;
    if (place?.id && !current) {
      if (looked.current === place.id) return placeNow(addresses[0] ?? null);
      looked.current = place.id; // perhaps just added in another tab: look once before dropping it
      void reloadAddresses();
    } else if (current && current.address !== place?.address) placeNow(current);
    else if (!place && addresses[0]) placeNow(addresses[0]);
  }, [session, addresses, place, reloadAddresses]);

  const put = useCallback(
    (restaurant: Cart["restaurant"], item: string, count: number, options: string[] = []) => {
      const same = cart?.restaurant.id === restaurant.id;
      if (cart && !same && !confirm(`Your basket has food from ${cart.restaurant.name}. Start a new one with ${restaurant.name}?`))
        return false;
      const old = same ? cart!.lines : [];
      const known = old.some((l) => sameLine(l, item, options));
      const lines = (known ? old.map((l) => (sameLine(l, item, options) ? { ...l, count } : l)) : [...old, { item, options, count }]).filter(
        (l) => l.count > 0,
      );
      setCart(lines.length ? { restaurant: { id: restaurant.id, name: restaurant.name }, lines } : null);
      return true;
    },
    [cart, setCart],
  );

  const value = useMemo<Store>(
    () => ({
      session, me, reloadMe: account.reload, place, setPlace, picking, setPicking, addresses, reloadAddresses: list.reload, cart, setCart, put,
      count: (cart?.lines ?? []).reduce((sum, l) => sum + l.count, 0),
    }),
    [session, me, account.reload, place, setPlace, picking, addresses, list.reload, cart, setCart, put],
  );
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export const saveAddress = (body: object, id?: string) =>
  api<Address>("CUSTOMER", `/customer/addresses${id ? `/${id}` : ""}`, { method: id ? "PUT" : "POST", body });
