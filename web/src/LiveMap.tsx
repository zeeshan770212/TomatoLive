import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { useEffect, useRef } from "react";
import { CITY, type Point } from "./api";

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

type Props = {
  pins: Pin[];
  line?: Point[];
  onPick?: (point: Point) => void;
  /** Where to look while there are no pins. */
  centre?: Point;
  /** Refits the view when this changes. By default, when pins come or go. */
  fitKey?: string;
  label: string;
};

export function LiveMap({ pins, line, onPick, centre = CITY, fitKey, label }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const markers = useRef(new Map<string, L.Marker>());
  const route = useRef<L.Polyline | null>(null);
  const pick = useRef(onPick);
  pick.current = onPick;

  useEffect(() => {
    const m = L.map(box.current!, { zoomControl: false, attributionControl: true });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    }).addTo(m);
    m.setView(centre, 14);
    m.on("click", (e) => pick.current?.({ lat: e.latlng.lat, lng: e.latlng.lng }));
    map.current = m;
    const resize = new ResizeObserver(() => m.invalidateSize());
    resize.observe(box.current!);
    return () => {
      resize.disconnect();
      m.remove();
      map.current = null;
      markers.current.clear();
      route.current = null;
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
    if (line && line.length > 1) {
      route.current ??= L.polyline([], { className: "route", weight: 4, dashArray: "2 9" }).addTo(m);
      route.current.setLatLngs(line);
    } else {
      route.current?.remove();
      route.current = null;
    }
  });

  const key = fitKey ?? pins.map((p) => p.id).join();
  useEffect(() => {
    if (!pins.length) return;
    map.current!.fitBounds(L.latLngBounds(pins.map((p) => [p.lat, p.lng])), {
      padding: [56, 56],
      maxZoom: 16,
      animate: false,
    });
    if (pins.length === 1) map.current!.setZoom(16, { animate: false });
    // Only when the set of pins changes, so a moving rider does not fight the user's panning.
  }, [key]);

  return <div ref={box} className="map" role="region" aria-label={label} />;
}
