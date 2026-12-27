import { useState } from "react";
import { type Address, api, type Point } from "../api";
import { fullAddress, locate, placeAt, PlaceSearch, Spot } from "../places";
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

function nearestArea(p: Point): string | null {
  const [name, away] = AREAS.map(([n, lat, lng]) => [n, metres(p, { lat, lng })] as const).sort((a, b) => a[1] - b[1])[0]!;
  return away < 6000 ? name : null;
}

/** For browsing, an area is enough. The exact address is asked for at checkout. */
export function PlacePicker() {
  const { addresses, place, setPlace, setPicking } = useStore();
  const [typed, setTyped] = useState("");
  const choose = (p: Place) => {
    setPlace(p);
    setPicking(false);
  };
  const words = typed.trim().toLowerCase();
  const areas = AREAS.filter(([name]) => name.toLowerCase().includes(words));
  return (
    <Dialog title="Where should we deliver?" onClose={() => setPicking(false)}>
      <PlaceSearch
        role="CUSTOMER"
        near={place}
        onTyped={setTyped}
        choose={(p) => choose({ label: p.name, address: p.address, lat: p.lat, lng: p.lng })}
      />
      <Action
        className="secondary wide"
        run={async () => {
          const here = await locate();
          const found = await placeAt("CUSTOMER", here);
          const area = nearestArea(here);
          choose({
            lat: here.lat,
            lng: here.lng,
            label: found?.name ?? (area ? `Near ${area}` : "Current location"),
            address: found?.address ?? "Your current location",
          });
        }}
      >
        <Icon name="pin" /> Use my current location
      </Action>
      {!words && !!addresses?.length && (
        <>
          <h3>Saved addresses</h3>
          <AddressChoices list={addresses} chosen={place?.id} choose={choose} />
        </>
      )}
      {!!areas.length && (
        <>
          <h3>Areas in Hyderabad</h3>
          <ul className="areas">
            {areas.map(([name, lat, lng]) => (
              <li key={name}>
                <button className="chip" aria-current={!place?.id && place?.label === name} onClick={() => choose({ label: name, address: "Hyderabad", lat, lng })}>
                  {name}
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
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
  const [area, setArea] = useState("");
  return (
    <Dialog title={start ? "Change address" : "Add an address"} onClose={onClose}>
      <Form
        submit="Save address"
        run={async ({ label, address, door, street, landmark }) => {
          if (!point) throw new Error("Search for your address, or move the map to your building.");
          const text = start ? address : fullAddress(door, street, landmark);
          await onSaved(await saveAddress({ label, address: text, lat: point.lat, lng: point.lng }, start?.id));
        }}
      >
        <Spot
          role="CUSTOMER"
          label="Delivery location"
          hint="Move the map until the pin is on your building. That's where the rider will come."
          point={point}
          setPoint={setPoint}
          setArea={setArea}
        />
        {start ? (
          <label>
            Full address
            <input name="address" defaultValue={start.address} maxLength={500} required />
            {area && !start.address.includes(area) && <small>The pin is at {area}. Check that the address matches.</small>}
          </label>
        ) : (
          <>
            <label>
              Flat, floor, and building
              <input name="door" placeholder="Flat 302, 3rd floor, Sai Residency" maxLength={120} autoComplete="address-line1" required />
            </label>
            <label>
              Street and area
              <input name="street" value={area} onChange={(e) => setArea(e.target.value)} maxLength={260} autoComplete="address-line2" required />
            </label>
            <label>
              Landmark, if it helps
              <input name="landmark" placeholder="Opposite the water tank" maxLength={100} />
            </label>
          </>
        )}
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

