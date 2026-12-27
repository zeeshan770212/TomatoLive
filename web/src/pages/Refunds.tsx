import { api, usePages } from "../api";
import { Action, dayAndTime, More, Problem, rupees, shortId } from "../ui";

type Refund = {
  id: string;
  order_id: string;
  restaurant: string;
  amount: number;
  why: string | null;
  status: "PENDING" | "PROCESSED" | "FAILED";
  problem: string | null;
  payment_reference: string | null;
  requested_at: string;
  refunded_at: string | null;
};

const STATE = {
  PENDING: () => "being sent back",
  PROCESSED: (r: Refund) => `refunded ${dayAndTime(r.refunded_at!)}`,
  FAILED: () => "refund refused",
};

export function Refunds({ acts }: { acts: boolean }) {
  const pages = usePages<Refund>("ADMIN", "/operations/refunds", "refunds");
  return (
    <main className="desk">
      <h1>Refunds</h1>
      <p className="soft">When a paid order is cancelled, the money goes back by itself. Refused refunds need you.</p>
      <Problem>{pages.error}</Problem>
      {pages.first !== null && !pages.items.length && <p>No refunds yet.</p>}
      <ul className="devices">
        {pages.items.map((r) => (
          <li key={r.id}>
            <span>
              <strong>
                {rupees(r.amount)}, {STATE[r.status](r)}
              </strong>
              <small>
                {[`Order #${shortId(r.order_id)} from ${r.restaurant}`, r.why, r.payment_reference?.startsWith("pay_") && r.payment_reference]
                  .filter(Boolean)
                  .join(", ")}
              </small>
              <Problem>{r.problem && `Razorpay said: ${r.problem}`}</Problem>
            </span>
            {acts && r.status === "FAILED" && (
              <Action
                className="secondary"
                run={async () => {
                  await api("ADMIN", `/operations/refunds/${r.id}/retry`, { method: "POST" });
                  await pages.reload();
                }}
              >
                Try again
              </Action>
            )}
          </li>
        ))}
      </ul>
      <More list={pages} />
    </main>
  );
}
