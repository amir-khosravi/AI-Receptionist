import { type Activity, clock, dayLabel, type DemoState, hourOf } from "./demo";

const FIRST_HOUR = 7;
const LAST_HOUR = 20;
const HOURS = Array.from({ length: LAST_HOUR - FIRST_HOUR }, (_, i) => FIRST_HOUR + i);

const place = (start: string, end: string) => {
  const from = Math.max(hourOf(start), FIRST_HOUR);
  const to = Math.min(hourOf(end), LAST_HOUR);
  const span = LAST_HOUR - FIRST_HOUR;
  return { top: `${((from - FIRST_HOUR) / span) * 100}%`, height: `${((to - from) / span) * 100}%` };
};

const STATUS: Record<string, string> = {
  new: "Request saved",
  matching: "Looking for a technician",
  awaiting_technician: "Waiting for a technician",
  technician_declined: "Technician said no",
  technician_timed_out: "Technician did not answer",
  technician_proposed_time: "Time offered and held",
  awaiting_customer_confirmation: "Waiting for the customer",
  confirming: "Writing the booking",
  confirmed: "Booked",
  cancelled: "Cancelled",
  expired: "Hold released",
  failed: "Passed to the office",
};

export function Day({ state }: { state: DemoState }) {
  const { request } = state;
  const people = Object.fromEntries(state.technicians.map((t) => [t.id, t.name]));
  return (
    <section className="panel day" aria-labelledby="day-title">
      <header>
        <div>
          <h2 id="day-title">{dayLabel(state.day)}</h2>
          <p>Technicians' calendars, Toronto time</p>
        </div>
        {request && (
          <p className={`status ${request.status}`} role="status">
            {STATUS[request.status] ?? request.status_text}
          </p>
        )}
      </header>
      <div className="grid">
        <div className="hours" aria-hidden="true">
          {HOURS.filter((h) => h % 2 === 0).map((h) => (
            <span key={h} style={{ top: `${((h - FIRST_HOUR) / (LAST_HOUR - FIRST_HOUR)) * 100}%` }}>
              {h > 12 ? h - 12 : h} {h < 12 ? "AM" : "PM"}
            </span>
          ))}
        </div>
        {state.technicians.map((t) => (
          <div key={t.id} className="person">
            <h3>{t.name}</h3>
            <ul>
              {t.shifts.map((s) => (
                <li key={s.start} className="shift" style={place(s.start, s.end)}>
                  <span className="sr">
                    Works {clock(s.start)} to {clock(s.end)}
                  </span>
                </li>
              ))}
              {request && <li className="window" style={place(request.window_start, request.window_end)} aria-hidden="true" />}
              {t.events.map((e) => (
                <li key={e.id} className={`event ${e.kind}`} style={place(e.start, e.end)}>
                  <b>{e.kind === "hold" ? "Held" : e.kind === "booked" ? "Booked" : e.subject}</b>
                  <span>
                    {clock(e.start)}
                    <span className="sr"> to {clock(e.end)}</span>
                  </span>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
      <div className="activity">
        <h3>What the booking code did</h3>
        {state.activity.length === 0 ? (
          <p>Nothing yet. Tool calls, status changes and texts are listed here.</p>
        ) : (
          <ol tabIndex={0} aria-label="Activity, newest first">
            {state.activity.toReversed().map((a) => (
              <li key={a.id}>
                <time dateTime={a.at}>{clock(a.at)}</time>
                <Entry activity={a} people={people} />
              </li>
            ))}
          </ol>
        )}
      </div>
    </section>
  );
}

function Entry({ activity, people }: { activity: Activity; people: Record<string, string> }) {
  if (activity.kind === "tool")
    return (
      <span>
        Tool <code>{activity.label}</code>
      </span>
    );
  if (activity.kind === "status")
    return (
      <span>
        <b>{STATUS[activity.label] ?? activity.label}</b>
      </span>
    );
  if (activity.kind === "text") return <span>Text to {people[activity.label] ?? "the customer"}</span>;
  return <span>{activity.label}</span>;
}
