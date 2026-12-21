import { type FormEvent, useEffect, useRef, useState } from "react";
import { clock, type DemoState, demo } from "./demo";

const REPLY_DEADLINE_MINUTES = 31;

interface Props {
  state: DemoState;
  onState(state: DemoState): void;
  onAnswered(): void;
}

export function Phone({ state, onState, onAnswered }: Props) {
  const awaiting = state.technicians.find((t) => t.awaiting_reply)?.id;
  const [selected, setSelected] = useState("tech_michael");
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const thread = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (awaiting) setSelected(awaiting);
  }, [awaiting]);

  const technician = state.technicians.find((t) => t.id === selected) ?? state.technicians[0]!;
  const texts = state.texts.filter((t) => t.party === technician.id);
  const open = technician.awaiting_reply;

  useEffect(() => {
    thread.current?.scrollTo({ top: thread.current.scrollHeight });
  }, [texts.length, selected]);

  const act = async (action: () => Promise<DemoState>) => {
    setBusy(true);
    try {
      const next = await action();
      onState(next);
      if (next.request?.status === "technician_proposed_time") onAnswered();
    } finally {
      setBusy(false);
    }
  };
  const reply = (body: string) => act(() => demo.reply(technician.id, body));

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const body = draft.trim();
    if (!body) return;
    setDraft("");
    void reply(body);
  };

  // An offer inside the customer's window that is not simply its start.
  const offer = state.request
    ? clock(new Date(Date.parse(state.request.window_start) + 90 * 60_000).toISOString())
    : "5:30 PM";

  return (
    <section className="phone" aria-labelledby="phone-title">
      <div className="screen">
        <header>
          <h2 id="phone-title">{technician.name}'s phone</h2>
          <p>{technician.trade}</p>
          <div className="people" role="group" aria-label="Whose phone">
            {state.technicians.map((t) => (
              <button key={t.id} aria-pressed={t.id === technician.id} onClick={() => setSelected(t.id)}>
                {t.name}
                {t.awaiting_reply && <span className="dot">needs a reply</span>}
              </button>
            ))}
          </div>
        </header>
        <div className="thread" ref={thread} role="log" aria-label={`Texts with ${technician.name}`} tabIndex={0}>
          {texts.length === 0 && <p className="empty">No texts yet. A job offer arrives here once the chat has sent one.</p>}
          {texts.map((t) => (
            <div key={t.id} className={`text ${t.direction}`}>
              <p>{t.body}</p>
              <time dateTime={t.at}>{clock(t.at)}</time>
            </div>
          ))}
        </div>
        <div className="answer">
          <div className="quick">
            {["YES", offer, "NO"].map((body) => (
              <button key={body} disabled={!open || busy} onClick={() => void reply(body)}>
                {body}
              </button>
            ))}
          </div>
          <form onSubmit={submit}>
            <input
              id="technician-reply"
              aria-label={`Reply as ${technician.name}`}
              placeholder={open ? "or type a reply" : "Nothing to answer"}
              maxLength={160}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              disabled={!open || busy}
            />
            <button type="submit" disabled={!open || busy || !draft.trim()}>
              Reply
            </button>
          </form>
          <button
            className="skip"
            disabled={!awaiting || busy}
            onClick={() => void act(() => demo.skip(REPLY_DEADLINE_MINUTES))}
          >
            Ignore it for 30 minutes
          </button>
        </div>
      </div>
    </section>
  );
}
