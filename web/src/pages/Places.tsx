import { useState } from "react";
import { type Address, api, CITY, type Point } from "../api";
import { LiveMap } from "../LiveMap";
import { type Place, saveAddress, useStore } from "../store";
import { Action, Dialog, Form, Icon, metres } from "../ui";

const AREAS: [string, number, number][] = [
  ["Abids", 17.3903, 78.4752], ["Ameerpet", 17.4375, 78.4483], ["Banjara Hills", 17.4156, 78.4347],
  ["Begumpet", 17.4447, 78.4664], ["Charminar", 17.3616, 78.4747], ["Dilsukhnagar", 17.3688, 78.5247],
  ["Gachibowli", 17.4401, 78.3489], ["Himayatnagar", 17.4021, 78.4847], ["Hitech City", 17.4435, 78.3772],
  ["Jubilee Hills", 17.4326, 78.4071], ["Kondapur", 17.4622, 78.3568], ["Koti", 17.385, 78.4867],
  ["Kukatpally", 17.4948, 78.3996], ["LB Nagar", 17.3457, 78.5522], ["Madhapur", 17.4483, 78.3915],
  ["Malakpet", 17.3747, 78.5009], ["Mehdipatnam", 17.3959, 78.433], ["Miyapur", 17.4969, 78.3548],
  ["Secunderabad", 17.4399, 78.4983], ["Tarnaka", 17.4283, 78.5383], ["Tolichowki", 17.3988, 78.4157],
  ["Uppal", 17.4058, 78.5591],
];

const locate = () =>
  new Promise<Point>((done, fail) =>
    navigator.geolocation.getCurrentPosition(
      (p) => done({ lat: p.coords.latitude, lng: p.coords.longitude }),
      () => fail(new Error("Your location isn't available. Choose an area instead.")),
      { enableHighAccuracy: true, timeout: 10_000 },
    ),
  );

function nearestArea(p: Point): string | null {
  const [name, away] = AREAS.map(([n, lat, lng]) => [n, metres(p, { lat, lng })] as const).sort((a, b) => a[1] - b[1])[0]!;
  return away < 6000 ? name : null;
}

/** For browsing, an area is enough. The exact address is asked for at checkout. */
export function PlacePicker() {
  const { addresses, place, setPlace, setPicking } = useStore();
  const [q, setQ] = useState("");
  const choose = (p: Place) => {
    setPlace(p);
    setPicking(false);
  };
  const found = AREAS.filter(([name]) => name.toLowerCase().includes(q.trim().toLowerCase()));
  return (
    <Dialog title="Where should we deliver?" onClose={() => setPicking(false)}>
      <Action
        className="secondary wide"
        run={async () => {
          const here = await locate();
          const area = nearestArea(here);
          if (!area) throw new Error("You seem to be outside Hyderabad, where we deliver. Choose an area instead.");
          choose({ ...here, label: "Current location", address: `Near ${area}` });
        }}
      >
        <Icon name="pin" /> Use my current location
      </Action>
      {!!addresses?.length && (
        <>
          <h3>Saved addresses</h3>
          <AddressChoices list={addresses} chosen={place?.id} choose={choose} />
        </>
      )}
      <label>
        Find your area
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Banjara Hills, Gachibowli…" />
      </label>
      <ul className="areas">
        {found.map(([name, lat, lng]) => (
          <li key={name}>
            <button className="chip" aria-current={!place?.id && place?.label === name} onClick={() => choose({ label: name, address: "Hyderabad", lat, lng })}>
              {name}
            </button>
          </li>
        ))}
        {!found.length && <li>We don't know that area. Try one close to it.</li>}
      </ul>
    </Dialog>
  );
}

export function AddressChoices({
  list,
  chosen,
  choose,
  from,
  reach,
}: {
  list: Address[];
  chosen?: string;
  choose: (a: Address) => void;
  from?: Point;
  reach?: number;
}) {
  return (
    <ul className="choices-list">
      {list.map((a) => {
        const far = !!from && !!reach && metres(from, a) > reach;
        return (
          <li key={a.id}>
            <button type="button" onClick={() => choose(a)} aria-pressed={a.id === chosen} disabled={far}>
              <Icon name="pin" />
              <span>
                <strong>{a.label}</strong>
                <small>{a.address}</small>
                {far && <small>Too far for this restaurant</small>}
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

export function AddressDialog({ start, onSaved, onClose }: { start: Address | null; onSaved: (a: Address) => Promise<void>; onClose: () => void }) {
  const { place } = useStore();
  const [point, setPoint] = useState<Point | null>(start ?? place);
  const [fit, setFit] = useState(0);
  return (
    <Dialog title={start ? "Change address" : "Add an address"} onClose={onClose}>
      <Form
        submit="Save address"
        run={async (v) => {
          if (!point) throw new Error("Tap the map to show the rider where to come.");
          await onSaved(await saveAddress({ ...v, lat: point.lat, lng: point.lng }, start?.id));
        }}
      >
        <div>
          <LiveMap
            label="Delivery location"
            centre={place ?? CITY}
            pins={point ? [{ id: "home", kind: "home", lat: point.lat, lng: point.lng }] : []}
            fitKey={String(fit)}
            onPick={setPoint}
          />
          <p className="hint">Tap your building on the map. That's where the rider will come.</p>
        </div>
        <Action
          className="link"
          run={async () => {
            setPoint(await locate());
            setFit(fit + 1);
          }}
        >
          Use my current location
        </Action>
        <label>
          Full address
          <input name="address" defaultValue={start?.address} placeholder="Flat, building, street, landmark" maxLength={500} required />
        </label>
        <label>
          Save as
          <input name="label" defaultValue={start?.label ?? "Home"} maxLength={40} required />
        </label>
      </Form>
    </Dialog>
  );
}

export function SavedAddresses() {
  const { addresses, reloadAddresses } = useStore();
  const [open, setOpen] = useState<Address | "new" | null>(null);
  return (
    <section>
      <h2>Saved addresses</h2>
      {addresses?.length === 0 && <p>None yet. Add one so checkout is quicker.</p>}
      <ul className="devices">
        {addresses?.map((a) => (
          <li key={a.id}>
            <span>
              <strong>{a.label}</strong>
              <small>{a.address}</small>
            </span>
            <button className="secondary" onClick={() => setOpen(a)}>
              Change
            </button>
            <Action
              className="quiet danger"
              run={async () => {
                await api("CUSTOMER", `/customer/addresses/${a.id}`, { method: "DELETE" });
                await reloadAddresses();
              }}
            >
              Remove
            </Action>
          </li>
        ))}
      </ul>
      <button className="secondary" onClick={() => setOpen("new")}>
        Add an address
      </button>
      {open && (
        <AddressDialog
          start={open === "new" ? null : open}
          onClose={() => setOpen(null)}
          onSaved={async () => {
            await reloadAddresses();
            setOpen(null);
          }}
        />
      )}
    </section>
  );
}

