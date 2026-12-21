import { useCallback, useEffect, useState } from "react";
import { About } from "./About";
import { Chat } from "./Chat";
import { type AgentKind, fetchAgentKind } from "./chat";
import { Day } from "./Day";
import { type DemoState, demo } from "./demo";
import { Phone } from "./Phone";

const REPO = "https://github.com/amir-khosravi/AI-Receptionist";
const POLL_MS = 4000;

type Side = "chat" | "phone" | "day";

export function App() {
  const [agent, setAgent] = useState<AgentKind | "connecting" | "offline">("connecting");
  const [state, setState] = useState<DemoState | null>(null);
  const [round, setRound] = useState(0);
  const [side, setSide] = useState<Side>("chat");

  const connect = useCallback(async () => {
    setAgent("connecting");
    try {
      const kind = await fetchAgentKind();
      // A scripted agent may come with the simulated booking; a page load starts it afresh.
      if (kind === "scripted") setState(await demo.reset().catch(() => null));
      setAgent(kind);
    } catch {
      setAgent("offline");
    }
  }, []);

  useEffect(() => void connect(), [connect]);

  const refresh = useCallback(async () => {
    const next = await demo.state().catch(() => null);
    if (next) setState(next);
  }, []);

  const simulated = state !== null;
  useEffect(() => {
    if (!simulated) return;
    const timer = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(timer);
  }, [simulated, refresh]);

  const startOver = async () => {
    if (simulated) setState(await demo.reset());
    setRound((n) => n + 1);
    setSide("chat");
  };

  const waiting = state?.technicians.some((t) => t.awaiting_reply) ?? false;

  return (
    <>
      <header className="hero">
        <nav aria-label="Main">
          <strong>AI Receptionist</strong>
          <a href="#built">How it is built</a>
          <a href={REPO}>Source code</a>
        </nav>
        <h1>It answers the chat, texts the plumber and books the job.</h1>
        <p className="lead">
          {simulated
            ? "Play both sides. Ask for a repair in the chat, then pick up the technician's phone and answer."
            : "Tell it what is wrong. It checks the technicians' calendars, texts one of them and gets back to you."}
        </p>
        <Banner agent={agent} simulated={simulated} onRetry={() => void connect()} />

        {simulated && (
          <div className="tabs" role="group" aria-label="Choose a view">
            {(["chat", "phone", "day"] as const).map((name) => (
              <button key={name} aria-pressed={side === name} onClick={() => setSide(name)}>
                {{ chat: "Customer", phone: "Technician", day: "Calendar" }[name]}
                {name === "phone" && waiting && <span className="dot">needs a reply</span>}
              </button>
            ))}
          </div>
        )}
        <main className={simulated ? "stage" : "stage live"} data-side={side}>
          <Chat
            key={round}
            agent={agent}
            state={state}
            onTurn={simulated ? refresh : undefined}
            onStartOver={() => void startOver()}
            onOpenPhone={() => setSide("phone")}
          />
          {state ? (
            <>
              <Phone state={state} onState={setState} onAnswered={() => setSide("chat")} />
              <Day state={state} />
            </>
          ) : (
            <NextSteps />
          )}
        </main>
      </header>
      <About repo={REPO} />
    </>
  );
}

function Banner(props: { agent: AgentKind | "connecting" | "offline"; simulated: boolean; onRetry(): void }) {
  if (props.agent === "connecting") return <p className="banner">Connecting to the receptionist…</p>;
  if (props.agent === "offline")
    return (
      <p className="banner">
        <b>The receptionist can't be reached.</b> It may still be starting up.{" "}
        <button onClick={props.onRetry}>Try again</button>
      </p>
    );
  if (props.agent === "live")
    return (
      <p className="banner">
        <b>Live AI agent.</b> Nexroza Plumbing is a fictional company, so no plumber will visit you.
      </p>
    );
  return (
    <p className="banner">
      <b>Simulation.</b>{" "}
      {props.simulated
        ? "The receptionist's replies are scripted, and no text or calendar entry leaves this computer. The booking code behind it is the real one."
        : "These replies are scripted test replies, not the AI agent. Nothing is booked."}
    </p>
  );
}

function NextSteps() {
  return (
    <section className="panel next" aria-labelledby="next-title">
      <h2 id="next-title">What happens after you ask</h2>
      <ol>
        <li>
          <b>A safety check.</b> Gas, flooding and electrical risks come before anything else.
        </li>
        <li>
          <b>A tracking reference.</b> You need it, with your phone number, to come back to the request.
        </li>
        <li>
          <b>A text to a technician.</b> It goes to someone with the right skill who is free in your time window.
        </li>
        <li>
          <b>A time held for you.</b> When they offer one, ask here for an update and say yes or no.
        </li>
        <li>
          <b>The booking.</b> You are told it is booked only once it is in the calendar.
        </li>
      </ol>
    </section>
  );
}
