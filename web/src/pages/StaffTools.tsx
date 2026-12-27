import { type ReactNode, useState } from "react";
import { api, type Approval, type StaffRole, usePages, usePoll, words } from "../api";
import { LiveMap } from "../LiveMap";
import { Action, Form, More, Problem } from "../ui";

const when = (iso: string) =>
  new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

type Kind = "restaurant" | "rider";
type Application = {
  kind: Kind;
  id: string;
  status: Approval;
  submitted_at: string;
  review_note: string | null;
  person: string | null;
  email: string | null;
  phone: string | null;
  name: string | null;
  address: string | null;
  lat: number | null;
  lng: number | null;
  licence_number: string | null;
  tax_number: string | null;
  vehicle_type: string | null;
  vehicle_number: string | null;
};
const STATUSES: [Approval, string][] = [
  ["PENDING", "Waiting"],
  ["APPROVED", "Approved"],
  ["REJECTED", "Sent back"],
  ["SUSPENDED", "Suspended"],
];

export function Approvals({ acts }: { acts: boolean }) {
  const [kind, setKind] = useState<Kind>("restaurant");
  const [status, setStatus] = useState<Approval>("PENDING");
  const pages = usePages<Application, { total: number }>(
    "ADMIN",
    `/staff/applications?kind=${kind}&status=${status}`,
    "applications",
    { ms: 10_000 },
  );
  return (
    <main className="desk">
      <h1>Approvals</h1>
      <div className="row">
        <select aria-label="Who" value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
          <option value="restaurant">Restaurants</option>
          <option value="rider">Riders</option>
        </select>
        <select aria-label="Status" value={status} onChange={(e) => setStatus(e.target.value as Approval)}>
          {STATUSES.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </div>
      <Problem>{pages.error}</Problem>
      {pages.first?.total === 0 && <p>{status === "PENDING" ? "Nobody is waiting." : "None."}</p>}
      {pages.more && (
        <p>
          Showing {pages.items.length} of {pages.first?.total}.
        </p>
      )}
      <ul className="cards">
        {pages.items.map((a) => (
          <li key={a.id}>
            <Card a={a} acts={acts} reload={pages.reload} />
          </li>
        ))}
      </ul>
      <More list={pages} />
    </main>
  );
}

const NEXT: Record<Approval, [string, string, boolean][]> = {
  PENDING: [
    ["APPROVE", "Approve", false],
    ["REJECT", "Send back", true],
  ],
  APPROVED: [["SUSPEND", "Suspend", true]],
  SUSPENDED: [["REINSTATE", "Reinstate", false]],
  REJECTED: [],
};

function Card({ a, acts, reload }: { a: Application; acts: boolean; reload: () => Promise<void> }) {
  const [explain, setExplain] = useState<string | null>(null);
  const decide = async (decision: string, note?: string) => {
    await api("ADMIN", `/staff/applications/${a.kind}/${a.id}`, { body: { decision, note } });
    await reload();
  };
  const facts: [string, ReactNode][] = [
    ["Person", a.person],
    ["Phone", a.phone],
    ["Email", a.email],
    ["Address", a.address],
    ["Vehicle", a.vehicle_type && words(a.vehicle_type)],
    ["Vehicle number", a.vehicle_number],
    [a.kind === "restaurant" ? "FSSAI licence" : "Driving licence", a.licence_number],
    ["GSTIN", a.tax_number],
    ["Sent", when(a.submitted_at)],
    ["Note", a.review_note],
  ];
  return (
    <article>
      <h2>{a.name ?? a.person ?? "Rider"}</h2>
      <dl className="facts">
        {facts.map(
          ([label, value]) =>
            value && (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ),
        )}
      </dl>
      {a.status === "PENDING" && a.lat !== null && a.lng !== null && (
        <LiveMap label="Restaurant location" pins={[{ id: a.id, kind: "restaurant", lat: a.lat, lng: a.lng }]} />
      )}
      {acts && !explain && (
        <div className="row">
          {NEXT[a.status].map(([decision, label, reason]) => (
            <Action
              key={decision}
              className={reason ? "secondary" : "primary"}
              run={async () => (reason ? setExplain(decision) : decide(decision))}
            >
              {label}
            </Action>
          ))}
        </div>
      )}
      {explain && (
        <Form submit={explain === "REJECT" ? "Send back" : "Suspend"} run={(v) => decide(explain, v.note)}>
          <label>
            {explain === "REJECT" ? "What should they change?" : "Why?"}
            <input name="note" maxLength={500} required autoFocus />
            <small>They will read this.</small>
          </label>
          <button type="button" className="quiet" onClick={() => setExplain(null)}>
            Never mind
          </button>
        </Form>
      )}
    </article>
  );
}

type Account = {
  id: string;
  name: string | null;
  email: string | null;
  phone: string | null;
  is_active: boolean;
  created_at: string;
};

export function Customers({ acts }: { acts: boolean }) {
  const [q, setQ] = useState("");
  const pages = usePages<Account>("ADMIN", `/staff/customers?q=${encodeURIComponent(q)}`, "accounts");
  const set = async (a: Account) => {
    const reason = prompt(a.is_active ? "Why are you blocking them?" : "Why are you unblocking them?")?.trim();
    if (!reason) return;
    await api("ADMIN", `/staff/customers/${a.id}/${a.is_active ? "block" : "unblock"}`, { body: { reason } });
    await pages.reload();
  };
  return (
    <main className="desk">
      <h1>Customers</h1>
      <Form submit="Search" className="row" run={async (v) => setQ(v.q ?? "")}>
        <input name="q" type="search" aria-label="Name, email or phone" placeholder="Name, email or phone" maxLength={100} />
      </Form>
      <Problem>{pages.error}</Problem>
      {pages.first !== null && !pages.items.length && <p>Nobody matches.</p>}
      <ul className="devices">
        {pages.items.map((a) => (
          <li key={a.id}>
            <span>
              <strong>{a.name ?? "No name yet"}</strong>
              <small>
                {[a.email, a.phone, `joined ${when(a.created_at)}`, a.is_active ? null : "blocked"]
                  .filter(Boolean)
                  .join(", ")}
              </small>
            </span>
            {acts && (
              <Action className="secondary" run={() => set(a)}>
                {a.is_active ? "Block" : "Unblock"}
              </Action>
            )}
          </li>
        ))}
      </ul>
      <More list={pages} />
    </main>
  );
}

type Member = {
  id: string;
  name: string | null;
  email: string | null;
  staff_role: StaffRole;
  is_active: boolean;
  two_step_ready: boolean;
};
const LEVELS: [StaffRole, string][] = [
  ["SUPPORT", "Support: can look"],
  ["OPERATIONS", "Operations: can approve and block"],
  ["SUPER_ADMIN", "Super admin: can also manage the team"],
];
const Levels = () =>
  LEVELS.map(([value, label]) => (
    <option key={value} value={value}>
      {label}
    </option>
  ));

export function Team({ me }: { me: string }) {
  const { data, error, reload } = usePoll<{ members: Member[] }>("ADMIN", "/staff/team");
  const [problem, setProblem] = useState("");
  const change = async (m: Member, body: Partial<Member>) => {
    await api("ADMIN", `/staff/team/${m.id}`, { method: "PATCH", body });
    await reload();
  };
  return (
    <main className="desk">
      <h1>Team</h1>
      <Problem>{error ?? problem}</Problem>
      <ul className="devices">
        {data?.members.map((m) => (
          <li key={m.id}>
            <span>
              <strong>{m.name ?? m.email}</strong>
              <small>
                {m.email}
                {!m.is_active && ", access removed"}
                {m.is_active && !m.two_step_ready && ", has not signed in yet"}
              </small>
            </span>
            {m.id === me ? (
              <small>You</small>
            ) : (
              <>
                <select
                  aria-label={`Access for ${m.name ?? m.email}`}
                  value={m.staff_role}
                  onChange={(e) =>
                    change(m, { staff_role: e.target.value as StaffRole }).then(
                      () => setProblem(""),
                      (e: Error) => setProblem(e.message),
                    )
                  }
                >
                  <Levels />
                </select>
                {m.two_step_ready && (
                  <Action
                    className="quiet"
                    run={async () => {
                      if (!confirm("They will link a new authenticator app at their next sign-in. Continue?")) return;
                      await api("ADMIN", `/staff/team/${m.id}/reset-two-step`, { method: "POST" });
                      await reload();
                    }}
                  >
                    Reset two-step
                  </Action>
                )}
                <Action className="quiet danger" run={() => change(m, { is_active: !m.is_active })}>
                  {m.is_active ? "Remove access" : "Restore access"}
                </Action>
              </>
            )}
          </li>
        ))}
      </ul>
      <section>
        <h2>Invite someone</h2>
        <Form
          submit="Send invitation"
          run={async (v, form) => {
            await api("ADMIN", "/staff/team", { body: v });
            form.reset();
            await reload();
          }}
        >
          <label>
            Name
            <input name="name" maxLength={120} required />
          </label>
          <label>
            Work email
            <input name="email" type="email" required />
          </label>
          <label>
            Access
            <select name="staff_role">
              <Levels />
            </select>
          </label>
        </Form>
      </section>
    </main>
  );
}

type Entry = {
  id: string;
  at: string;
  actor: string | null;
  action: string;
  subject_id: string;
  details: Record<string, unknown>;
};

export function Audit() {
  const pages = usePages<Entry>("ADMIN", "/staff/audit", "entries");
  return (
    <main className="desk">
      <h1>What staff changed</h1>
      <Problem>{pages.error}</Problem>
      {pages.first !== null && !pages.items.length && <p>Nothing yet.</p>}
      <div className="scroll">
        <table>
          <tbody>
            {pages.items.map((e) => (
              <tr key={e.id}>
                <td>{when(e.at)}</td>
                <td>{e.actor}</td>
                <td>{words(e.action.replaceAll(".", " "))}</td>
                <td title={e.subject_id}>
                  {Object.values(e.details)
                    .filter((v) => v !== null)
                    .map((v) => (typeof v === "string" ? v : JSON.stringify(v)))
                    .join(", ") || e.subject_id.slice(0, 8)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <More list={pages} />
    </main>
  );
}
