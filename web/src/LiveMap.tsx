import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { useCallback, useEffect, useRef, useState } from "react";
import { CITY, type Point } from "./api";
import { Icon } from "./ui";

export type Pin = Point & {
  id: string;
  kind: "restaurant" | "home" | "rider";
  label?: string;
  faded?: boolean;
};

const ICONS = {
  restaurant: '<path d="M7 4v6a3 3 0 0 0 6 0V4M10 4v16M17 20V4c-3 2-3 8 0 9"/>',
  home: '<path d="M4 11 12 4l8 7M6 10v9h12v-9"/>',
  rider: '<circle cx="6" cy="17" r="3"/><circle cx="18" cy="17" r="3"/><path d="M6 17h6l3-7h-4M15 10l3 7M14 6h3"/>',
};

/** Solid along known roads, dashed for a straight line. A later stretch is drawn fainter. */
export type Line = { points: Point[]; solid?: boolean; later?: boolean };

type Props = {
  pins: Pin[];
  lines?: Line[];
  /** Pins to keep in view as they move, until the user moves the map. Adds the map buttons. */
  keep?: string[];
  onPick?: (point: Point) => void;
  /** Where to look while there are no pins. */
  centre?: Point;
  /** Refits the view when this changes. By default, when pins come or go. */
  fitKey?: string;
  label: string;
};

export function LiveMap({ pins, lines = [], keep, onPick, centre = CITY, fitKey, label }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const markers = useRef(new Map<string, L.Marker>());
  const routes = useRef<L.Polyline[]>([]);
  const fitting = useRef(false);
  const [moved, setMoved] = useState(false); // by the user, so the map must not move by itself
  const pick = useRef(onPick);
  pick.current = onPick;

  useEffect(() => {
    const m = L.map(box.current!, { zoomControl: false, attributionControl: true });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    }).addTo(m);
    m.setView(centre, 14);
    const user = () => fitting.current || setMoved(true);
    m.on("dragstart", user);
    m.on("zoomstart", user);
    m.on("click", (e) => pick.current?.({ lat: e.latlng.lat, lng: e.latlng.lng }));
    map.current = m;
    const resize = new ResizeObserver(() => m.invalidateSize());
    resize.observe(box.current!);
    return () => {
      resize.disconnect();
      m.remove();
      map.current = null;
      markers.current.clear();
      routes.current = [];
    };
  }, []);

  useEffect(() => {
    const m = map.current!;
    const seen = new Set<string>();
    for (const pin of pins) {
      seen.add(pin.id);
      let marker = markers.current.get(pin.id);
      if (!marker) {
        const icon = L.divIcon({
          className: `pin ${pin.kind}`,
          html: `<svg viewBox="0 0 24 24">${ICONS[pin.kind]}</svg>`,
          iconSize: [34, 34],
        });
        marker = L.marker(pin, { icon, keyboard: false, alt: pin.label ?? pin.kind }).addTo(m);
        markers.current.set(pin.id, marker);
      }
      marker.setLatLng(pin);
      marker.setOpacity(pin.faded ? 0.45 : 1);
      if (pin.label) {
        // As text, never HTML: names come from other people.
        const text = document.createElement("span");
        text.textContent = pin.label;
        if (marker.getTooltip()) marker.setTooltipContent(text);
        else marker.bindTooltip(text, { direction: "top", offset: [0, -16] });
      }
    }
    for (const [id, marker] of markers.current)
      if (!seen.has(id)) {
        marker.remove();
        markers.current.delete(id);
      }
    while (routes.current.length > lines.length) routes.current.pop()!.remove();
    lines.forEach(({ points, solid, later }, n) => {
      const drawn = (routes.current[n] ??= L.polyline([], { className: "route", interactive: false }).addTo(m));
      drawn.setLatLngs(points);
      drawn.setStyle({ weight: solid ? 5 : 4, dashArray: solid ? "" : "2 9", opacity: later ? 0.4 : 1 });
    });
  });

  const fit = useCallback((shown: Point[]) => {
    const m = map.current!;
    fitting.current = true;
    // Markers glide between pings, but must not glide when the map itself jumps.
    box.current!.classList.add("still");
    m.fitBounds(L.latLngBounds(shown.map((p) => [p.lat, p.lng])), { padding: [56, 56], maxZoom: 17, animate: false });
    if (shown.length === 1) m.setZoom(16, { animate: false });
    fitting.current = false;
    requestAnimationFrame(() => requestAnimationFrame(() => box.current?.classList.remove("still")));
  }, []);

  const key = fitKey ?? pins.map((p) => p.id).join();
  useEffect(() => {
    if (pins.length && !keep) fit(pins);
    // Only when the set of pins changes, so a moving rider does not fight the user's panning.
  }, [key]);

  const kept = keep ? pins.filter((p) => keep.includes(p.id)) : [];
  const where = kept.map((p) => `${p.id}${p.lat},${p.lng}`).join();
  const aim = kept.map((p) => p.id).join();
  const aimed = useRef("");
  useEffect(() => {
    if (!kept.length || moved) return;
    const m = map.current!;
    const bounds = L.latLngBounds(kept.map((p) => [p.lat, p.lng]));
    const zoom = Math.min(17, m.getBoundsZoom(bounds, false, L.point(112, 112)));
    const lost = !m.getBounds().pad(-0.12).contains(bounds);
    if (aimed.current !== aim || lost || (kept.length > 1 && zoom > m.getZoom())) fit(kept);
    aimed.current = aim;
  }, [where, moved]);

  const zoom = (by: number) => {
    setMoved(true);
    map.current!.setZoom(map.current!.getZoom() + by);
  };
  return (
    <div className="map">
      <div ref={box} role="region" aria-label={label} />
      {keep && (
        <div className="map-buttons">
          <button type="button" aria-label="Zoom in" onClick={() => zoom(1)}>
            +
          </button>
          <button type="button" aria-label="Zoom out" onClick={() => zoom(-1)}>
            −
          </button>
          {moved && (
            <button
              type="button"
              aria-label="Centre the map"
              onClick={() => {
                aimed.current = "";
                setMoved(false);
              }}
            >
              <Icon name="pin" />
            </button>
          )}
        </div>
      )}
    </div>
  );
}
