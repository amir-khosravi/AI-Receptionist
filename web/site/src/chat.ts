/** Client for the chat API. The contract is in web/INTEGRATION.md. */

export type AgentKind = "live" | "scripted";

export interface TurnHandlers {
  onSession(id: string): void;
  onDelta(text: string): void;
}

export type TurnResult =
  | { ok: true }
  | { ok: false; reply: string; retryable: boolean; waitSeconds: number };

const CONNECTION_LOST = "The connection dropped, so that message was not saved. Please try again.";
const OFFLINE = "You seem to be offline. Check your connection and try again.";

export interface ServerEvent {
  event: string;
  data: Record<string, string>;
}

/** Splits a Server-Sent Events body that arrives in arbitrary pieces. */
export class EventParser {
  private buffer = "";

  push(chunk: string): ServerEvent[] {
    this.buffer += chunk;
    const blocks = this.buffer.split("\n\n");
    this.buffer = blocks.pop() ?? "";
    return blocks.flatMap((block) => {
      const fields = new Map(
        block.split("\n").map((line): [string, string] => {
          const colon = line.indexOf(": ");
          return [line.slice(0, colon), line.slice(colon + 2)];
        }),
      );
      const event = fields.get("event");
      const data = fields.get("data");
      return event && data ? [{ event, data: JSON.parse(data) as Record<string, string> }] : [];
    });
  }
}

export async function fetchAgentKind(): Promise<AgentKind> {
  const response = await fetch("/api/v1/info");
  if (!response.ok) throw new Error(`info: ${response.status}`);
  return ((await response.json()) as { agent: AgentKind }).agent;
}

function failure(reply: string, retryable = true, waitSeconds = 0): TurnResult {
  return { ok: false, reply, retryable, waitSeconds };
}

export async function sendTurn(
  message: string,
  sessionId: string | null,
  website: string,
  handlers: TurnHandlers,
): Promise<TurnResult> {
  try {
    const response = await fetch("/api/v1/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, message, website }),
    });
    if (!response.ok) {
      // Checks that fail before the stream starts answer with plain JSON.
      const body = (await response.json().catch(() => ({}))) as {
        status?: string;
        reply?: string;
        session_id?: string;
        retry_after_seconds?: number;
      };
      if (body.session_id) handlers.onSession(body.session_id);
      const daily = body.status === "daily_limit";
      return failure(
        body.reply ?? "The receptionist is not available right now. Please try again in a minute.",
        !daily && body.status !== "invalid",
        daily ? 0 : (body.retry_after_seconds ?? 0),
      );
    }
    if (!response.body) return failure(CONNECTION_LOST);

    const parser = new EventParser();
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return failure(CONNECTION_LOST);
      for (const { event, data } of parser.push(value)) {
        if (event === "session") handlers.onSession(data.session_id ?? "");
        else if (event === "delta") handlers.onDelta(data.text ?? "");
        else if (event === "done") return { ok: true };
        else if (event === "error") return failure(data.reply ?? CONNECTION_LOST, data.status !== "filtered");
      }
    }
  } catch {
    return failure(navigator.onLine ? CONNECTION_LOST : OFFLINE);
  }
}

export function findReference(text: string): string | null {
  return /\bNX-[A-Z0-9]{8,16}\b/.exec(text)?.[0] ?? null;
}
