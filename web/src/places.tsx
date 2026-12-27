import { useEffect, useRef, useState } from "react";
import { api, CITY, type Point, type Role } from "./api";
import { PinMap } from "./PinMap";
import { Action, Icon, km, metres } from "./ui";

export type Found = Point & { name: string; address: string };

export const locate = () =>
  new Promise<Point & { accuracy: number }>((done, fail) => {
    if (!("geolocation" in navigator)) return fail(new Error("This device can't share its location."));
    navigator.geolocation.getCurrentPosition(
      (p) => done({ lat: p.coords.latitude, lng: p.coords.longitude, accuracy: p.coords.accuracy }),
      (e) =>
        fail(
          new Error(
            e.code === e.PERMISSION_DENIED
              ? "Location is turned off for this site. Allow it in your browser, or search instead."
              : "Your location isn't available right now. Search for your address instead.",
          ),
        ),
      { enableHighAccuracy: true, timeout: 10_000 },
    );
  });

/** The street and area at a point. Null when nobody knows, which must never stop anyone. */
export const placeAt = (role: Role, p: Point): Promise<Found | null> =>
  api<{ places: Found[] }>(role, `/places/at?lat=${p.lat}&lng=${p.lng}`).then(
    (reply) => reply.places[0] ?? null,
    () => null,
  );

const inWords = (p: Found) => `${p.name}, ${p.address}`.slice(0, 260);
export const fullAddress = (door = "", street = "", landmark = "") => [door, street, landmark].filter(Boolean).join(", ");

export function PlaceSearch({
  role,
  near,
  choose,
  onTyped,
}: {
  role: Role;
  near: Point | null;
  choose: (place: Found) => void;
  onTyped?: (typed: string) => void;
}) {
  const [typed, setTyped] = useState("");
  const [got, setGot] = useState<{ words: string; places: Found[]; error: string } | null>(null);
  const words = typed.trim();
  const from = useRef(near);
  from.current = near;
  useEffect(() => {
    if (words.length < 3) return setGot(null);
    let current = true;
    const timer = setTimeout(() => {
      const { lat, lng } = from.current ?? CITY;
      api<{ places: Found[] }>(role, `/places?q=${encodeURIComponent(words)}&lat=${lat}&lng=${lng}`).then(
        ({ places }) => current && setGot({ words, places, error: "" }),
        (e: Error) => current && setGot({ words, places: [], error: e.message }),
      );
    }, 350);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [role, words]);
  const take = (place: Found) => {
    setTyped("");
    onTyped?.("");
    choose(place);
  };
  return (
    <div className="find">
      <label className="search">
        <Icon name="search" />
        <input
          type="search"
          value={typed}
          aria-label="Search for an address"
          placeholder="Search for your street, building, or area"
          maxLength={200}
          autoComplete="off"
          onChange={(e) => {
            setTyped(e.target.value);
            onTyped?.(e.target.value);
          }}
          onKeyDown={(e) => {
            if (e.key !== "Enter") return;
            e.preventDefault(); // it would send the form around it
            if (got?.words === words && got.places[0]) take(got.places[0]);
          }}
        />
      </label>
      <div aria-live="polite">
        {words.length >= 3 && got?.words !== words && <p className="hint">Searching…</p>}
        {got?.words === words && (got.error || !got.places.length) && (
          <p className="hint">{got.error || "Nothing found. Try the street or area, without the flat number."}</p>
        )}
      </div>
      {!!got?.places.length && (
        <ul>
          {got.places.map((p) => (
            <li key={`${p.lat},${p.lng}`}>
              <button type="button" onClick={() => take(p)}>
                <Icon name="pin" />
                <span>
                  <strong>{p.name}</strong>
                  <small>{p.address}</small>
                </span>
                {near && <small>{km(metres(near, p))}</small>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Search, GPS, and a map with a pin, for one exact point. Says which street and area it is in. */
export function Spot({
  role,
  label,
  hint,
  point,
  setPoint,
  setArea,
}: {
  role: Role;
  label: string;
  hint: string;
  point: Point | null;
  setPoint: (point: Point) => void;
  setArea: (area: string) => void;
}) {
  const [blur, setBlur] = useState(0); // how unsure the device was, in metres
  const named = useRef<Point | null>(null); // a point whose address is known already
  useEffect(() => {
    if (!point || (named.current && metres(named.current, point) < 15)) return;
    let current = true;
    const timer = setTimeout(async () => {
      const found = await placeAt(role, point);
      if (!current || !found) return;
      named.current = point;
      setArea(inWords(found));
    }, 500);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [role, point?.lat, point?.lng]);
  return (
    <div className="spot">
      <PlaceSearch
        role={role}
        near={point}
        choose={(p) => {
          named.current = { lat: p.lat, lng: p.lng };
          setBlur(0);
          setPoint({ lat: p.lat, lng: p.lng });
          setArea(inWords(p));
        }}
      />
      <PinMap label={label} value={point} onChange={setPoint} />
      <p className="hint">{hint}</p>
      {blur > 100 && (
        <p className="notice">Your device only knows where it is to within {km(blur)}, so check the pin.</p>
      )}
      <Action
        className="link"
        run={async () => {
          const here = await locate();
          setBlur(here.accuracy);
          setPoint({ lat: here.lat, lng: here.lng });
        }}
      >
        Use my current location
      </Action>
    </div>
  );
}
