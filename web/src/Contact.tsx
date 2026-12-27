import { useEffect, useRef, useState } from "react";
import { api, type Role, usePoll } from "./api";
import { clock, Icon, Problem } from "./ui";

type Conversation = {
  open: boolean;
  contact: { name: string | null; phone: string | null } | null;
  messages: { id: number; sender: "CUSTOMER" | "RIDER"; text: string; sent_at: string }[];
};

/** Messages and a call between a customer and the rider bringing their order. */
export function Contact({ role, orderId, who, quick }: { role: Role; orderId: string; who: string; quick: string[] }) {
  const { data, reload } = usePoll<Conversation>(role, `/orders/${orderId}/messages`, 3000);
  const mark = `tomato-live:read:${role}:${orderId}`;
  const [open, setOpen] = useState(false);
  const [read, setRead] = useState(() => Number(localStorage.getItem(mark) ?? 0));
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const log = useRef<HTMLDivElement>(null);
  const messages = data?.messages ?? [];
  const last = messages.at(-1)?.id ?? 0;
  const unread = messages.filter((m) => m.sender !== role && m.id > read).length;

  useEffect(() => {
    if (!open || !last) return;
    localStorage.setItem(mark, String(last));
    setRead(last);
    log.current?.scrollTo({ top: log.current.scrollHeight });
  }, [open, last, mark]);

  if (!data?.open) return null;
  const send = async (text: string) => {
    if (!text.trim() || busy) return;
    setBusy(true);
    setProblem("");
    try {
      await api(role, `/orders/${orderId}/messages`, { body: { text } });
      setDraft((now) => (now === text ? "" : now));
      await reload();
    } catch (e) {
      setProblem((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const phone = data.contact?.phone;
  return (
    <div className="contact">
      <div className="row">
        <button type="button" className="secondary" aria-expanded={open} onClick={() => setOpen(!open)}>
          <Icon name="chat" size={20} /> Message {who}
          {unread > 0 && <b className="count" aria-label={`${unread} unread`}>{unread}</b>}
        </button>
        {phone && (
          <a className="secondary" href={`tel:${phone}`} title={phone}>
            <Icon name="phone" size={20} /> Call
          </a>
        )}
      </div>
      {open && (
        <>
          <div className="log" ref={log} aria-live="polite">
            {messages.map((m) => (
              <p key={m.id} className={m.sender === role ? "mine" : ""}>
                {m.text}
                <time>{clock(m.sent_at)}</time>
              </p>
            ))}
          </div>
          <div className="row">
            {quick.map((text) => (
              <button key={text} type="button" className="chip" disabled={busy} onClick={() => send(text)}>
                {text}
              </button>
            ))}
          </div>
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              void send(draft);
            }}
          >
            <input value={draft} onChange={(e) => setDraft(e.target.value)} aria-label={`Message to ${who}`} placeholder="Write a message" maxLength={500} />
            <button className="secondary" disabled={busy}>
              Send
            </button>
          </form>
          <Problem>{problem}</Problem>
          {phone && <small>Calls use your phone's own number. The number is {phone.replace("+91", "+91 ")}.</small>}
        </>
      )}
    </div>
  );
}
