import { useState } from "react";
import { api, type Me, type Point, usePoll } from "../api";
import { Spot } from "../places";
import { Form } from "../ui";
import { PhoneField } from "./Doors";

type Application = {
  name: string;
  address: string;
  licence_number: string | null;
  tax_number: string | null;
  vehicle_type: string | null;
  vehicle_number: string | null;
} & Point;

/** The way from a confirmed email to an approved business. */
export function Apply({ me, onSent }: { me: Me; onSent: () => Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const status = me.approval_status;
  const step = status === null ? 1 : status === "PENDING" && !editing ? 2 : 1;
  const kitchen = me.role === "RESTAURANT";
  const steps = ["Email confirmed", kitchen ? "Restaurant details" : "Vehicle details", "We check them", kitchen ? "Start selling" : "Start riding"];
  return (
    <main className="desk apply">
      <ol className="path">
        {steps.map((s, n) => (
          <li key={s} className={n < step ? "done" : ""} aria-current={n === step ? "step" : undefined}>
            {s}
          </li>
        ))}
      </ol>
      {status === "REJECTED" && (
        <div className="notice">
          <strong>We need you to change something</strong>
          <p>{me.review_note}</p>
        </div>
      )}
      {step === 2 ? (
        <>
          <h1>We're checking your details</h1>
          <p>
            We'll email {me.email} as soon as it's done, and this page will open by itself.
            {kitchen && " You can prepare your menu in the meantime."}
          </p>
          <button className="secondary" onClick={() => setEditing(true)}>
            Correct my details
          </button>
        </>
      ) : (
        <Details
          me={me}
          exists={status !== null}
          onSent={async () => {
            await onSent();
            setEditing(false);
          }}
        />
      )}
    </main>
  );
}

function Details({ me, exists, onSent }: { me: Me; exists: boolean; onSent: () => Promise<void> }) {
  const kitchen = me.role === "RESTAURANT";
  const path = kitchen ? "/restaurant/application" : "/rider/application";
  const before = usePoll<Application>(me.role, exists ? path : null).data;
  if (exists && !before) return null;
  return kitchen ? (
    <RestaurantDetails me={me} before={before} path={path} onSent={onSent} />
  ) : (
    <RiderDetails me={me} before={before} path={path} onSent={onSent} />
  );
}

type FormProps = { me: Me; before: Application | null; path: string; onSent: () => Promise<void> };

const known = (me: Me) => !!me.name && !!me.phone;

/** Google tells us a name at most, so ask for what is missing. */
function Person({ me, label }: { me: Me; label: string }) {
  if (known(me)) return null;
  return (
    <>
      <label>
        {label}
        <input name="person" autoComplete="name" defaultValue={me.name ?? ""} maxLength={120} required />
      </label>
      <PhoneField value={me.phone} />
    </>
  );
}

/** Saves the person first and returns the fields about the business. */
async function savePerson(me: Me, { person, phone, ...rest }: Record<string, string>) {
  if (!known(me)) await api(me.role, "/auth/me", { method: "PATCH", body: { name: person, phone } });
  return rest;
}

function RestaurantDetails({ me, before, path, onSent }: FormProps) {
  const [place, setPlace] = useState<Point | null>(before);
  const [address, setAddress] = useState(before?.address ?? "");
  const [typed, setTyped] = useState(!!before?.address); // their own words are never replaced
  return (
    <>
      <h1>Tell us about your restaurant</h1>
      <Form
        submit="Send for approval"
        run={async (v) => {
          if (!place) throw new Error("Search for your restaurant, or move the map to it.");
          const body = { ...(await savePerson(me, v)), tax_number: v.tax_number || null, lat: place.lat, lng: place.lng };
          await api("RESTAURANT", path, { method: "PUT", body });
          await onSent();
        }}
      >
        <Person me={me} label="Owner's name" />
        <label>
          Restaurant name
          <input name="name" defaultValue={before?.name} maxLength={200} required />
        </label>
        <Spot
          role="RESTAURANT"
          label="Restaurant location"
          hint="Move the map until the pin is on your door. That's where riders will collect."
          point={place}
          setPoint={setPlace}
          setArea={(area) => typed || setAddress(area)}
        />
        <label>
          Address
          <input
            name="address"
            value={address}
            onChange={(e) => {
              setTyped(true);
              setAddress(e.target.value);
            }}
            maxLength={500}
            required
          />
        </label>
        <label>
          FSSAI licence number
          <input name="licence_number" inputMode="numeric" defaultValue={before?.licence_number ?? ""} maxLength={40} required />
          <small>14 digits, on your food licence</small>
        </label>
        <label>
          GSTIN, if you have one
          <input name="tax_number" defaultValue={before?.tax_number ?? ""} maxLength={40} />
        </label>
      </Form>
    </>
  );
}

const VEHICLES = [
  ["SCOOTER", "Scooter"],
  ["MOTORCYCLE", "Motorcycle"],
  ["ELECTRIC", "Electric scooter"],
  ["BICYCLE", "Bicycle"],
] as const;

function RiderDetails({ me, before, path, onSent }: FormProps) {
  const [vehicle, setVehicle] = useState(before?.vehicle_type ?? "SCOOTER");
  return (
    <>
      <h1>What do you ride?</h1>
      <Form
        submit="Send for approval"
        run={async (v) => {
          await api("RIDER", path, { method: "PUT", body: { ...(await savePerson(me, v)), vehicle_type: vehicle } });
          await onSent();
        }}
      >
        <Person me={me} label="Your name" />
        <fieldset className="choices">
          <legend>Vehicle</legend>
          {VEHICLES.map(([value, label]) => (
            <label key={value}>
              <input type="radio" name="vehicle_type" value={value} checked={vehicle === value} onChange={() => setVehicle(value)} />
              {label}
            </label>
          ))}
        </fieldset>
        {vehicle !== "BICYCLE" && (
          <>
            <label>
              Vehicle number
              <input name="vehicle_number" placeholder="TS09AB1234" defaultValue={before?.vehicle_number ?? ""} maxLength={40} required />
            </label>
            <label>
              Driving licence number
              <input name="licence_number" placeholder="TS0920150001234" defaultValue={before?.licence_number ?? ""} maxLength={40} required />
            </label>
          </>
        )}
      </Form>
    </>
  );
}
