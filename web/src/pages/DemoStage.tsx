import { useEffect, useState } from "react";
import { Link } from "react-router";
import { type Address, api, type Demo, freshToken, signIn } from "../api";
import { Logo, Problem } from "../ui";

/** All four apps at once. They are the real pages, talking to the real API. */
export function DemoStage() {
  const [demo, setDemo] = useState<Demo | null>(null);
  const [kitchen, setKitchen] = useState("");
  const [run, setRun] = useState(0);
  const [error, setError] = useState("");

  const start = async (restaurant: string, fresh: boolean) => {
    setError("");
    try {
      await signIn("/demo/session", { role: "RESTAURANT", restaurant_id: restaurant });
      for (const role of ["CUSTOMER", "RIDER", "ADMIN"] as const)
        if (fresh || !(await freshToken(role))) await signIn("/demo/session", { role });
      const saved = await api<{ addresses: Address[] }>("CUSTOMER", "/customer/addresses");
      if (!saved.addresses.length)
        await api("CUSTOMER", "/customer/addresses", {
          body: { label: "Home", address: "Flat 402, Lotus Heights, King Koti", lat: 17.3925, lng: 78.488 },
        });
      setKitchen(restaurant);
      setRun((n) => n + 1);
    } catch (e) {
      setError((e as Error).message);
    }
  };
  useEffect(() => {
    api<Demo>(null, "/demo").then(
      (d) => {
        setDemo(d);
        void start(d.restaurants[0]!.id, false);
      },
      () => setError("The demo is switched off here."),
    );
  }, []);

  const name = demo?.restaurants.find((r) => r.id === kitchen)?.name;
  return (
    <div className="stage">
      <header>
        <Logo />
        <p>
          {name
            ? `Put the rider online, then order from ${name}. Accept it in the kitchen and watch the map.`
            : "Setting the table…"}
        </p>
        {demo && (
          <select aria-label="Demo kitchen" value={kitchen} onChange={(e) => start(e.target.value, false)}>
            {demo.restaurants.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>
        )}
        <button className="secondary" onClick={() => start(kitchen, true)} disabled={!kitchen}>
          Start over
        </button>
        <Link to="/">Exit</Link>
      </header>
      <Problem>{error}</Problem>
      {run > 0 && (
        <main key={run}>
          <iframe title="Customer" className="customer" src={`/customer${kitchen ? `/r/${kitchen}` : ""}`} />
          <iframe title="Restaurant" className="restaurant" src="/restaurant" />
          <iframe title="Rider" className="rider" src="/rider" allow="geolocation" />
          <iframe title="Operations" className="ops-frame" src="/ops" />
        </main>
      )}
    </div>
  );
}
