/** The simulated booking's extra routes (demo/local_demo/app.py). A live deployment does not have them. */

export interface CalendarEvent {
  id: string;
  subject: string;
  start: string;
  end: string;
  kind: "busy" | "hold" | "booked";
}

export interface Technician {
  id: string;
  name: string;
  trade: string;
  shifts: { start: string; end: string }[];
  events: CalendarEvent[];
  awaiting_reply: boolean;
}

export interface Text {
  id: string;
  party: string;
  direction: "in" | "out";
  body: string;
  at: string;
}

export interface Activity {
  id: string;
  kind: "tool" | "status" | "text" | "clock";
  label: string;
  outcome: string;
  at: string;
}

export interface DemoState {
  now: string;
  day: string;
  request: {
    status: string;
    status_text: string;
    job: string;
    emergency: boolean;
    window_start: string;
    window_end: string;
  } | null;
  technicians: Technician[];
  texts: Text[];
  activity: Activity[];
  suggestions: string[];
}

async function call(path: string, body?: object): Promise<DemoState> {
  const response = await fetch(`/api/demo/${path}`, {
    method: body ? "POST" : "GET",
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) throw new Error(`demo ${path}: ${response.status}`);
  return (await response.json()) as DemoState;
}

export const demo = {
  state: () => call("state"),
  reset: () => call("reset", {}),
  reply: (technicianId: string, body: string) => call("technician-reply", { technician_id: technicianId, body }),
  skip: (minutes: number) => call("skip", { minutes }),
};

const clockFormat = new Intl.DateTimeFormat("en-CA", {
  timeZone: "America/Toronto",
  hour: "numeric",
  minute: "2-digit",
  hour12: true,
});

/** "5:30 PM" in Toronto. */
export function clock(iso: string): string {
  return clockFormat.format(new Date(iso)).replace("a.m.", "AM").replace("p.m.", "PM").replace(/\s/g, " ");
}

/** Hours since midnight, read from the local part of the timestamp the server sent. */
export function hourOf(iso: string): number {
  return Number(iso.slice(11, 13)) + Number(iso.slice(14, 16)) / 60;
}

export function dayLabel(day: string): string {
  return new Intl.DateTimeFormat("en-CA", { weekday: "long", month: "long", day: "numeric", timeZone: "UTC" }).format(
    new Date(`${day}T12:00:00Z`),
  );
}
