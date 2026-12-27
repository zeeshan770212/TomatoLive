import type L from "leaflet";
import { useEffect, useRef } from "react";
import { CITY, type Point } from "./api";
import { baseMap } from "./LiveMap";
import { Icon, metres } from "./ui";

/** Choosing a point: the pin stays in the middle and the map moves under it. */
export function PinMap({ value, onChange, label }: { value: Point | null; onChange: (point: Point) => void; label: string }) {
  const box = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const change = useRef(onChange);
  change.current = onChange;

  useEffect(() => {
    // Zooming keeps the middle, so that it never moves the pin off the building.
    const m = baseMap(box.current!, { scrollWheelZoom: "center", touchZoom: "center", doubleClickZoom: "center" });
    m.setView(value ?? CITY, value ? 17 : 12);
    m.on("click", (e) => m.panTo(e.latlng));
    let last = m.getCenter();
    m.on("moveend", () => {
      const { lat, lng } = m.getCenter();
      // A resize also reports, and must not choose a point nobody chose.
      if (metres(last, { lat, lng }) < 1) return;
      last = m.getCenter();
      change.current({ lat, lng });
    });
    map.current = m;
    const resize = new ResizeObserver(() => m.invalidateSize({ animate: false }));
    resize.observe(box.current!);
    return () => {
      resize.disconnect();
      m.remove();
      map.current = null;
    };
  }, []);

  useEffect(() => {
    const m = map.current!;
    // Only for a point that came from elsewhere, not for the map's own report.
    if (value && metres(m.getCenter(), value) > 1) m.setView(value, 17, { animate: false });
  }, [value?.lat, value?.lng]);

  return (
    <div className="map pinmap">
      <div ref={box} role="region" aria-label={label} />
      <span className="stake" aria-hidden="true">
        <Icon name="pin" size={44} />
      </span>
      <div className="map-buttons">
        <button type="button" aria-label="Zoom in" onClick={() => map.current!.zoomIn()}>
          +
        </button>
        <button type="button" aria-label="Zoom out" onClick={() => map.current!.zoomOut()}>
          −
        </button>
      </div>
    </div>
  );
}
