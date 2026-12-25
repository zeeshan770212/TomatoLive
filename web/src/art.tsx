/** Food drawn from above. Nothing here is a photo of a real restaurant's dish. */

function seeded(text: string) {
  let seed = [...text].reduce((h, c) => Math.imul(h ^ c.charCodeAt(0), 16777619) >>> 0, 2166136261);
  return () => (seed = (Math.imul(seed, 1103515245) + 12345) & 0x7fffffff) / 0x7fffffff;
}

function Scatter({
  seed, n, x, y, r, rx, ry, colours,
}: { seed: string; n: number; x: number; y: number; r: number; rx: number; ry: number; colours: string[] }) {
  const next = seeded(seed);
  return Array.from({ length: n }, (_, i) => {
    const angle = next() * Math.PI * 2;
    const away = Math.sqrt(next()) * r;
    const cx = x + Math.cos(angle) * away;
    const cy = y + Math.sin(angle) * away;
    const turn = Math.round(next() * 180);
    const fill = colours[Math.floor(next() * colours.length)];
    return <ellipse key={i} cx={cx} cy={cy} rx={rx} ry={ry} transform={`rotate(${turn} ${cx} ${cy})`} fill={fill} />;
  });
}

const Leaf = ({ x, y, turn, size = 1 }: { x: number; y: number; turn: number; size?: number }) => (
  <g transform={`translate(${x} ${y}) rotate(${turn}) scale(${size})`}>
    <path d="M0 0C10-16 32-16 44 0 32 16 10 16 0 0Z" fill="#3f8a3a" />
    <path d="M0 0C10-16 32-16 44 0Z" fill="#5aa84c" />
    <path d="M-8 0H40" stroke="#2c6a2b" strokeWidth="2" />
  </g>
);

const Katori = ({ x, y, r = 50, fill, light, children }: { x: number; y: number; r?: number; fill: string; light: string; children?: React.ReactNode }) => (
  <g>
    <circle cx={x + 6} cy={y + 9} r={r} fill="#8d979b" opacity=".55" />
    <circle cx={x} cy={y} r={r} fill="#f7f9f9" />
    <circle cx={x} cy={y} r={r - 4} fill="#b9c2c5" />
    <circle cx={x} cy={y + 2} r={r - 8} fill={fill} />
    <path d={`M${x - r * 0.6} ${y - r * 0.12}A${r * 0.62} ${r * 0.62} 0 0 1 ${x + r * 0.2} ${y - r * 0.56}`} fill="none" stroke={light} strokeWidth="6" strokeLinecap="round" />
    {children}
  </g>
);

const Lime = ({ x, y, r }: { x: number; y: number; r: number }) => (
  <g transform={`translate(${x} ${y})`}>
    <circle cx="4" cy="6" r={r} fill="#7d160a" opacity=".35" />
    <circle r={r} fill="#7fb52f" />
    <circle r={r * 0.86} fill="#f2f6c9" />
    {[0, 60, 120, 180, 240, 300].map((a) => (
      <path key={a} d={`M0-3 L${r * 0.32}-${r * 0.66} Q0-${r * 0.88}-${r * 0.32}-${r * 0.66}Z`} transform={`rotate(${a})`} fill="#c4dc62" />
    ))}
  </g>
);

export function Table() {
  return (
    <svg className="feast" viewBox="-50 0 800 620" preserveAspectRatio="xMaxYMid slice" aria-hidden="true">
      <defs>
        <radialGradient id="steel" cx=".35" cy=".3" r=".9">
          <stop offset="0" stopColor="#fbfcfc" />
          <stop offset="1" stopColor="#c3cbce" />
        </radialGradient>
        <radialGradient id="copper" cx=".35" cy=".3" r=".9">
          <stop offset="0" stopColor="#d98b52" />
          <stop offset="1" stopColor="#8b431d" />
        </radialGradient>
      </defs>
      {/* thali */}
      <circle cx="464" cy="350" r="262" fill="#8e1c0d" opacity=".5" />
      <circle cx="450" cy="330" r="262" fill="url(#steel)" />
      <circle cx="450" cy="330" r="238" fill="#aeb8bc" />
      <circle cx="450" cy="334" r="234" fill="#e6eaeb" />
      <Katori x={300} y={250} r={58} fill="#e5a11d" light="#f6cd6a">
        <Scatter seed="dal" n={14} x={300} y={254} r={36} rx={5} ry={3} colours={["#b8391f", "#4f8a34", "#f7d98a"]} />
      </Katori>
      <Katori x={404} y={168} r={58} fill="#4c7430" light="#86ab57">
        {[[388, 158, 12], [414, 184, 40], [422, 150, 70], [390, 188, 20]].map(([x, y, t]) => (
          <g key={x} transform={`rotate(${t} ${x} ${y})`}>
            <rect x={x! - 10} y={y! - 8} width="22" height="19" rx="4" fill="#d9c79c" />
            <rect x={x! - 11} y={y! - 11} width="22" height="19" rx="4" fill="#fff6df" />
          </g>
        ))}
      </Katori>
      <Katori x={530} y={164} r={58} fill="#9c2f17" light="#d5694a">
        <Scatter seed="rajma" n={16} x={530} y={168} r={36} rx={9} ry={6} colours={["#6d1c10", "#7e2413", "#8a2a17"]} />
      </Katori>
      <Katori x={626} y={256} r={54} fill="#fbf7ee" light="#fff">
        <Scatter seed="raita" n={18} x={626} y={258} r={34} rx={5} ry={3} colours={["#6fa84a", "#d9503a", "#cfd9a8"]} />
      </Katori>
      <Katori x={636} y={384} r={52} fill="#e2a65e" light="#f4d3a0">
        {[[622, 378], [650, 392]].map(([x, y]) => (
          <g key={x}>
            <circle cx={x} cy={y} r="19" fill="#6a2a10" />
            <circle cx={x! - 3} cy={y! - 4} r="14" fill="#8d3f1a" />
            <ellipse cx={x! - 7} cy={y! - 9} rx="5" ry="3" fill="#d18a55" />
          </g>
        ))}
      </Katori>
      {/* rice */}
      <path d="M356 352c0-62 40-96 98-94 62 2 98 40 92 98-4 54-46 84-100 82-54-2-90-32-90-86Z" fill="#c4c7bd" />
      <path d="M352 344c0-62 40-94 98-92 62 2 96 38 92 94-4 54-46 82-100 80-54-2-90-30-90-82Z" fill="#fbf9f0" />
      <Scatter seed="rice" n={110} x={448} y={338} r={80} rx={9} ry={2.8} colours={["#fff", "#efeada", "#e3dcc6"]} />
      <Leaf x={432} y={326} turn={-30} size={0.8} />
      <Leaf x={456} y={332} turn={40} size={0.65} />
      {/* rotis */}
      {[[404, 494, 62], [486, 502, 58]].map(([x, y, r]) => (
        <g key={x}>
          <circle cx={x! + 3} cy={y! + 6} r={r} fill="#8d979b" opacity=".6" />
          <circle cx={x} cy={y} r={r} fill="#c9924f" />
          <circle cx={x! - 1} cy={y! - 2} r={r! - 3} fill="#f0cd97" />
          <Scatter seed={`roti${x}`} n={13} x={x!} y={y!} r={r! - 18} rx={8} ry={5} colours={["#c98c4b", "#dba769", "#b87534"]} />
        </g>
      ))}
      {/* biryani */}
      <circle cx="146" cy="466" r="172" fill="#8e1c0d" opacity=".5" />
      <circle cx="134" cy="450" r="172" fill="url(#copper)" />
      <circle cx="134" cy="450" r="152" fill="#5f2a10" />
      <circle cx="134" cy="456" r="146" fill="#e8b148" />
      <Scatter seed="biryani" n={260} x={134} y={454} r={136} rx={12} ry={3.4} colours={["#fff4d2", "#f6d37c", "#ee9d32", "#fff9e8", "#d9772a"]} />
      <Scatter seed="onion" n={26} x={134} y={454} r={116} rx={14} ry={3} colours={["#6b2a12", "#87401d"]} />
      {[[84, 410, -20], [178, 502, 30]].map(([x, y, t]) => (
        <g key={x} transform={`rotate(${t} ${x} ${y})`}>
          <ellipse cx={x! + 3} cy={y! + 6} rx="38" ry="29" fill="#a45a1e" opacity=".6" />
          <ellipse cx={x} cy={y} rx="38" ry="29" fill="#fffdf6" />
          <circle cx={x! + 4} cy={y} r="17" fill="#f0a01c" />
          <circle cx={x! + 1} cy={y! - 4} r="10" fill="#f9c04c" />
        </g>
      ))}
      <path d="M142 372c34-12 72 6 76 38 2 26-26 40-54 30-30-8-54-52-22-68Z" fill="#7a2d10" />
      <path d="M142 368c34-12 68 4 72 34 0 24-26 34-50 26-30-10-52-46-22-60Z" fill="#b75420" />
      <path d="M156 378c18-6 36 2 42 14" fill="none" stroke="#e39350" strokeWidth="7" strokeLinecap="round" />
      <Leaf x={96} y={486} turn={-60} />
      <Leaf x={112} y={492} turn={10} size={0.8} />
      <Leaf x={168} y={440} turn={70} size={0.7} />
      {/* samosas and chutney */}
      <circle cx="152" cy="140" r="118" fill="#8e1c0d" opacity=".5" />
      <circle cx="142" cy="128" r="118" fill="#fffaf0" />
      <circle cx="142" cy="130" r="92" fill="#f1e4cb" />
      {[[106, 96, -14], [186, 112, 24], [118, 176, 8]].map(([x, y, t]) => (
        <g key={x} transform={`translate(${x} ${y}) rotate(${t})`}>
          <path d="M4-34 48 34Q4 48-40 36Z" fill="#a8641f" opacity=".45" />
          <path d="M0-40 44 28Q0 42-44 30Z" fill="#dc9234" />
          <path d="M0-40-10 32Q-28 34-44 30Z" fill="#f0b65a" />
          <path d="M-34 24Q0 36 34 22" fill="none" stroke="#b76f22" strokeWidth="4" strokeDasharray="6 6" />
        </g>
      ))}
      <Katori x={196} y={182} r={34} fill="#4b8b35" light="#8dc070" />
      <Lime x={276} y={70} r={34} />
      <Lime x={330} y={30} r={26} />
      <Lime x={712} y={82} r={40} />
      <Leaf x={286} y={596} turn={-24} size={1.4} />
      <Leaf x={700} y={556} turn={200} size={1.3} />
    </svg>
  );
}

const DISHES = [
  { ground: "#fbd9c5", rim: "#fff", food: "#d9682b", bits: ["#f3a14c", "#fff0c9", "#9c3515", "#5b9a42"] },
  { ground: "#dcebc9", rim: "#fffdf4", food: "#5d8f36", bits: ["#8fbd58", "#fff4d9", "#d8452f", "#3a6b25"] },
  { ground: "#fde7a9", rim: "#fff", food: "#e4a11b", bits: ["#f9d060", "#b8391f", "#fff6da", "#4f8a34"] },
  { ground: "#f6cbc6", rim: "#fffaf6", food: "#a8321d", bits: ["#d9583d", "#f6d7a0", "#6d1c10", "#6fa84a"] },
  { ground: "#e8dbc8", rim: "#fff", food: "#f3ead3", bits: ["#fff", "#e5b356", "#c9d9a0", "#d8693a"] },
];

/** Stands in until the restaurant adds a photo: the same drawing every time for one name. */
export function Drawn({ name }: { name: string }) {
  const next = seeded(name);
  const look = DISHES[Math.floor(next() * DISHES.length)]!;
  return (
    <svg className="drawn" viewBox="0 0 240 160" preserveAspectRatio="xMidYMid slice" aria-hidden="true" style={{ background: look.ground }}>
      <circle cx="126" cy="92" r="66" fill="#3a1a10" opacity=".14" />
      <circle cx="120" cy="82" r="66" fill={look.rim} />
      <circle cx="120" cy="82" r="52" fill="#000" opacity=".08" />
      <circle cx="120" cy="84" r="50" fill={look.food} />
      <Scatter seed={name} n={44} x={120} y={84} r={42} rx={7} ry={3.4} colours={look.bits} />
      <Leaf x={104} y={80} turn={Math.round(next() * 90) - 45} size={0.7} />
    </svg>
  );
}

export function Photo({ url, name, className = "" }: { url: string | null; name: string; className?: string }) {
  return (
    <span className={`photo ${className}`}>
      {url ? <img src={url} alt="" loading="lazy" decoding="async" /> : <Drawn name={name} />}
    </span>
  );
}
