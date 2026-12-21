const STEPS = [
  ["Chat page", "React and TypeScript. It only talks to the chat API and holds no keys."],
  ["Chat API", "FastAPI in a container. Sessions, rate limits and a daily cap in Redis; replies are streamed."],
  ["Agent", "A Microsoft Foundry agent. It talks to the customer and can act only through ten MCP tools."],
  ["Booking service", "Azure Functions in Python. Matching, the state machine, queues and timers. Every rule lives here."],
  ["Outlook and SMS", "Live calendars through Microsoft Graph, texts through Twilio or Azure Communication Services."],
] as const;

const RULES = [
  [
    "Booked means it is in the calendar",
    "The receptionist may say so only after the calendar entry is written, and a retry cannot write it twice.",
    "How a booking is confirmed",
    "0009-confirm-bookings-with-a-lease-and-idempotent-calendar-writes.md",
  ],
  [
    "An offered time is held",
    "When a technician offers a time, it is blocked in their calendar while the customer decides.",
    "How holds and deadlines work",
    "0011-booking-lifecycle-holds-notices-and-emergencies.md",
  ],
  [
    "No AI reads the technician's text",
    "Replies such as “not 4, 5:30 works” go through a tested parser. If it is unsure, it asks again.",
    "How replies are read",
    "0010-deterministic-technician-reply-parsing.md",
  ],
  [
    "A public link can't run up a bill",
    "Replicas, model quota, daily turns and logs are all capped in the system itself.",
    "How costs are capped",
    "0014-low-cost-public-demo-environment.md",
  ],
] as const;

export function About({ repo }: { repo: string }) {
  return (
    <>
      <section className="band" id="built">
        <h2>One message, five parts</h2>
        <ol className="chain">
          {STEPS.map(([name, text]) => (
            <li key={name}>
              <h3>{name}</h3>
              <p>{text}</p>
            </li>
          ))}
        </ol>
      </section>
      <section className="band rules">
        <h2>Rules the code keeps, whatever the AI says</h2>
        <ul>
          {RULES.map(([name, text, link, adr]) => (
            <li key={name}>
              <h3>{name}</h3>
              <p>{text}</p>
              <a href={`${repo}/blob/main/docs/adr/${adr}`}>{link}</a>
            </li>
          ))}
        </ul>
      </section>
      <section className="band privacy" id="privacy">
        <h2>Privacy</h2>
        <p>
          <b>In the simulation</b>, everything you type stays in the memory of the computer that runs it and is gone when
          you start over.
        </p>
        <p>
          <b>With the live agent</b>, your messages are processed by a Microsoft Foundry model, and the request you make
          (name, phone, address, problem) is stored in the project's own Azure account so that it can be booked.
          Technicians see your postal area by text and your details only in a confirmed calendar entry. Message text is
          kept out of the logs. This page sets no cookies and has no tracking.
        </p>
      </section>
      <footer className="band">
        <p>
          Built by Amirreza Khosravi. Nexroza Plumbing and its technicians are fictional. <a href={repo}>Source code on GitHub</a>
        </p>
      </footer>
    </>
  );
}
