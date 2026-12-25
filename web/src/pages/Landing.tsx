import { useEffect, useState } from "react";
import { Link } from "react-router";
import { api, type Demo } from "../api";
import { Logo } from "../ui";

const DOORS = [
  ["/customer", "I'm hungry", "Pick a restaurant, pay, and follow your rider on the map."],
  ["/restaurant", "I run a kitchen", "Take orders as tickets and call a rider when food is ready."],
  ["/rider", "I ride", "Get the nearest pickups and thirty seconds to say yes."],
  ["/ops", "I keep the city moving", "See every rider and order, and why one is late."],
] as const;

export function Landing() {
  const [demo, setDemo] = useState(false);
  useEffect(() => {
    api<Demo>(null, "/demo").then(() => setDemo(true), () => setDemo(false));
  }, []);
  return (
    <div className="landing">
      <header>
        <Logo />
        <a href="/docs">API docs</a>
      </header>
      <main>
        <div className="pitch">
          <h1>Dinner is on its way. Watch it move.</h1>
          <p>
            Tomato Live sends each ready order to the nearest free rider within a second, and shows
            the customer every turn until the doorbell rings.
          </p>
          {demo && (
            <Link className="primary big" to="/demo">
              Open the live demo
            </Link>
          )}
        </div>
        <svg className="journey" viewBox="0 0 520 420" role="img" aria-label="A route from a restaurant to a home">
          <g className="streets">
            <path d="M-10 90H530M-10 200H530M-10 320H530M90-10V430M230-10V430M380-10V430M-10 400 260-10M300 430 530 150" />
          </g>
          <path id="ride" className="ridden" d="M90 90H230V200H380V320H440" />
          <circle className="stop from" cx="90" cy="90" r="17" />
          <path className="stop to" d="M424 338v-22l18-15 18 15v22z" />
          <g className="mover">
            <circle r="15" />
            <circle r="5" className="core" />
            <animateMotion dur="7s" repeatCount="indefinite" calcMode="spline" keyTimes="0;1" keySplines=".4 0 .4 1">
              <mpath href="#ride" />
            </animateMotion>
          </g>
        </svg>
      </main>
      <ul className="doors">
        {DOORS.map(([to, title, text]) => (
          <li key={to}>
            <Link to={to}>
              <strong>{title}</strong>
              <span>{text}</span>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}
