import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import { type AgentKind, findReference, sendTurn } from "./chat";
import type { DemoState } from "./demo";
import { Rich } from "./Rich";

const MAX_CHARS = 1000;
const OPENERS = ["My water heater is dripping", "My kitchen drain is blocked", "A pipe has burst"];

interface Item {
  id: number;
  from: "you" | "agent" | "error";
  text: string;
  /** Number of customer texts shown before this message, so both appear in the order they happened. */
  after: number;
}

interface Props {
  agent: AgentKind | "connecting" | "offline";
  state: DemoState | null;
  onTurn?: () => Promise<void>;
  onStartOver(): void;
  onOpenPhone(): void;
}

export function Chat({ agent, state, onTurn, onStartOver, onOpenPhone }: Props) {
  const [items, setItems] = useState<Item[]>([]);
  const [draft, setDraft] = useState("");
  const [website, setWebsite] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const [wait, setWait] = useState(0);
  const [agreed, setAgreed] = useState(false);
  const [copied, setCopied] = useState(false);
  const session = useRef<string | null>(null);
  const nextId = useRef(0);
  const log = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  const texts = state?.texts.filter((t) => t.party === "customer") ?? [];
  const ready = agent === "live" || agent === "scripted";
  const mayWrite = agent === "scripted" || agreed;
  const locked = !ready || !mayWrite || busy || wait > 0;
  const lastAgent = items.findLast((i) => i.from === "agent");
  const reference = items.map((i) => (i.from === "agent" ? findReference(i.text) : null)).findLast(Boolean);
  const suggestions = items.length === 0 ? OPENERS : (state?.suggestions ?? []);
  const waiting = state?.technicians.find((t) => t.awaiting_reply);

  // Braces matter: scrollTo returns a promise in newer browsers, and an effect must return nothing.
  const toEnd = () => {
    log.current?.scrollTo({ top: log.current.scrollHeight });
  };
  useEffect(toEnd, [items, texts.length, waiting?.id]);
  useEffect(() => {
    // The log shrinks when the reference or the suggestions appear below it.
    const observer = new ResizeObserver(toEnd);
    observer.observe(log.current!);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (wait <= 0) return;
    const timer = setTimeout(() => setWait(wait - 1), 1000);
    return () => clearTimeout(timer);
  }, [wait]);

  const add = (from: Item["from"], text: string) => {
    const id = nextId.current++;
    setItems((all) => [...all, { id, from, text, after: texts.length }]);
    return id;
  };

  const send = async (text: string) => {
    if (locked) return;
    setBusy(true);
    setFailed(null);
    setItems((all) => all.filter((i) => i.from !== "error"));
    const mine = add("you", text);
    const answer = add("agent", "");
    const result = await sendTurn(text, session.current, website, {
      onSession: (id) => (session.current = id),
      onDelta: (piece) =>
        setItems((all) => all.map((i) => (i.id === answer ? { ...i, text: i.text + piece } : i))),
    });
    if (!result.ok) {
      // The turn was not saved: take it back out of the log and offer to send it again.
      setItems((all) => all.filter((i) => i.id !== answer && i.id !== mine));
      add("error", result.reply);
      setWait(result.waitSeconds);
      if (result.retryable) setFailed(text);
      else setDraft(text);
    }
    await onTurn?.();
    setBusy(false);
    // On a phone, focusing would reopen the keyboard over the reply.
    if (matchMedia("(pointer: fine)").matches) input.current?.focus({ preventScroll: true });
  };

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    const text = draft.trim();
    if (!text || locked) return;
    setDraft("");
    void send(text);
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  };

  const copy = async () => {
    if (!reference) return;
    await navigator.clipboard.writeText(reference);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const notices = (from: number, to: number) =>
    texts.slice(from, to).map((t) => (
      <div key={`t${t.id}`} className="sms">
        <b>Text to your phone</b>
        <p>{t.body}</p>
      </div>
    ));

  let shown = 0;
  return (
    <section className="panel chat" aria-labelledby="chat-title">
      <header>
        <div>
          <h2 id="chat-title">Nexroza Plumbing</h2>
          <p>{agent === "live" ? "AI receptionist" : "Receptionist"}</p>
        </div>
        {items.length > 0 && !busy && <button onClick={onStartOver}>Start over</button>}
      </header>

      <div className="log" ref={log} role="log" aria-label="Conversation" aria-busy={busy} tabIndex={0}>
        <div className="msg agent">
          <p>Hi, I'm the receptionist at Nexroza Plumbing. What's going on?</p>
        </div>
        {items.map((item) => {
          const before = notices(shown, item.after);
          shown = Math.max(shown, item.after);
          return (
            <div key={item.id} className="entry">
              {before}
              <div className={`msg ${item.from}`} dir="auto">
                {item.text ? (
                  <Rich text={item.text} />
                ) : (
                  <span className="typing" aria-label="Writing a reply">
                    <i />
                    <i />
                    <i />
                  </span>
                )}
              </div>
            </div>
          );
        })}
        {notices(shown, texts.length)}
        {failed && !busy && (
          <button className="retry" disabled={wait > 0} onClick={() => void send(failed)}>
            {wait > 0 ? `Send again in ${wait} s` : "Send again"}
          </button>
        )}
        {waiting && !busy && (
          <button className="to-phone" onClick={onOpenPhone}>
            {waiting.name} has a text. Answer it
          </button>
        )}
      </div>

      {reference && lastAgent && (
        <p className="reference">
          <span>
            Reference <b>{reference}</b>
          </span>
          <button onClick={() => void copy()}>{copied ? "Copied" : "Copy"}</button>
          {!state && (
            <button
              onClick={() => {
                setDraft(`What's the status of ${reference}? My phone ends in `);
                input.current?.focus();
              }}
            >
              Check status
            </button>
          )}
        </p>
      )}

      {agent === "live" && !agreed ? (
        <div className="consent">
          <p>
            To send a technician, the receptionist asks for your name, phone, address and the problem. This is a
            demo, so made-up details are fine. <a href="#privacy">What happens to them</a>
          </p>
          <button onClick={() => setAgreed(true)}>Start the chat</button>
        </div>
      ) : (
        <>
          {suggestions.length > 0 && !busy && ready && (
            <div className="chips" role="group" aria-label="Suggested answers">
              {suggestions.map((text) => (
                <button key={text} title={text} onClick={() => void send(text)} disabled={locked}>
                  {text.length > 40 ? "Use sample details" : text}
                </button>
              ))}
            </div>
          )}
          <form onSubmit={submit}>
            <input
              className="honeypot"
              name="website"
              tabIndex={-1}
              autoComplete="off"
              aria-hidden="true"
              value={website}
              onChange={(e) => setWebsite(e.target.value)}
            />
            <textarea
              id="message"
              ref={input}
              aria-label="Your message"
              placeholder="Describe the problem"
              rows={1}
              maxLength={MAX_CHARS}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={onKeyDown}
              disabled={!ready}
            />
            <button type="submit" disabled={locked || !draft.trim()}>
              Send
            </button>
          </form>
        </>
      )}
    </section>
  );
}
