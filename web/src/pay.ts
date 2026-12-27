import { api } from "./api";

type Reply = {
  paid: boolean;
  razorpay: {
    key_id: string;
    order_id: string;
    amount: number;
    currency: string;
    seconds_left: number;
    name: string | null;
    email: string | null;
    phone: string | null;
  } | null;
};
type Success = { razorpay_payment_id: string; razorpay_signature: string };
declare global {
  interface Window {
    Razorpay?: new (options: object) => { open: () => void };
  }
}

/** CHECKING: Razorpay took the payment, but it isn't confirmed here yet. */
export type Outcome = "PAID" | "CHECKING" | "CLOSED";

/** `opened` is called when the payment window appears. It covers the page, and Razorpay does not
 * always say when it is closed after an error, so nothing may stay disabled behind it. */
export async function pay(orderId: string, opened: () => void): Promise<Outcome> {
  const { paid, razorpay: r } = await api<Reply>("CUSTOMER", "/payments/checkout", { body: { order_id: orderId } });
  if (paid || !r) return "PAID";
  await load();
  const done = await new Promise<Success | null>((resolve) => {
    new window.Razorpay!({
      key: r.key_id,
      order_id: r.order_id,
      amount: r.amount,
      currency: r.currency,
      name: "Tomato Live",
      description: "Food order",
      timeout: r.seconds_left,
      prefill: { name: r.name ?? "", email: r.email ?? "", contact: r.phone ?? "" },
      theme: { color: "#dc341e" },
      handler: resolve,
      modal: { ondismiss: () => resolve(null), confirm_close: true },
    }).open();
    opened();
  });
  if (!done) return "CLOSED";
  const { razorpay_payment_id, razorpay_signature } = done;
  const reply = await api<Reply>("CUSTOMER", "/payments/razorpay/confirm", {
    body: { order_id: orderId, razorpay_payment_id, razorpay_signature },
  }).catch(() => ({ paid: false })); // the server also hears from Razorpay itself
  return reply.paid ? "PAID" : "CHECKING";
}

/** Only fetched by people who pay. */
function load() {
  if (window.Razorpay) return Promise.resolve();
  return new Promise<void>((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "https://checkout.razorpay.com/v1/checkout.js";
    script.onload = () => resolve();
    script.onerror = () => {
      script.remove();
      reject(new Error("We couldn't open the payment window. Check your connection and try again."));
    };
    document.head.append(script);
  });
}
