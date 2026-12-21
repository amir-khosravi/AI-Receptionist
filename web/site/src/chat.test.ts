import { afterEach, describe, expect, it, vi } from "vitest";
import { EventParser, findReference, sendTurn } from "./chat";

afterEach(() => vi.unstubAllGlobals());

function respond(body: string | object, init: ResponseInit = {}) {
  const text = typeof body === "string" ? body : JSON.stringify(body);
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(text, init)));
  vi.stubGlobal("navigator", { onLine: true });
}

async function turn() {
  let text = "";
  let session = "";
  const result = await sendTurn("hi", null, "", {
    onDelta: (piece) => (text += piece),
    onSession: (id) => (session = id),
  });
  return { result, text, session };
}

describe("EventParser", () => {
  it("joins events split across chunks", () => {
    const parser = new EventParser();
    expect(parser.push('event: delta\ndata: {"te')).toEqual([]);
    expect(parser.push('xt": "a: b"}\n\nevent: done\n')).toEqual([{ event: "delta", data: { text: "a: b" } }]);
    expect(parser.push('data: {"status": "ok"}\n\n')).toEqual([{ event: "done", data: { status: "ok" } }]);
  });
});

describe("sendTurn", () => {
  it("collects the session and the text", async () => {
    respond(
      'event: session\ndata: {"session_id": "s1"}\n\nevent: delta\ndata: {"text": "Hel"}\n\n' +
        'event: delta\ndata: {"text": "lo"}\n\nevent: done\ndata: {"status": "ok"}\n\n',
    );
    expect(await turn()).toEqual({ result: { ok: true }, text: "Hello", session: "s1" });
  });

  it("treats a stream without an ending as a failed turn", async () => {
    respond('event: delta\ndata: {"text": "Hel"}\n\n');
    expect((await turn()).result).toMatchObject({ ok: false, retryable: true });
  });

  it("reports how long to wait when rate limited", async () => {
    respond({ status: "rate_limited", reply: "Slow down", retry_after_seconds: 40 }, { status: 429 });
    expect((await turn()).result).toEqual({ ok: false, reply: "Slow down", retryable: true, waitSeconds: 40 });
  });

  it("offers no retry once the daily limit is reached", async () => {
    respond({ status: "daily_limit", reply: "Tomorrow", retry_after_seconds: 9000 }, { status: 429 });
    expect((await turn()).result).toMatchObject({ retryable: false, waitSeconds: 0 });
  });

  it("survives an error page that is not JSON", async () => {
    respond("<html>", { status: 502 });
    expect((await turn()).result).toMatchObject({ ok: false, retryable: true });
  });
});

it("finds a tracking reference", () => {
  expect(findReference("Your reference is NX-QWL6A99EPNOR.")).toBe("NX-QWL6A99EPNOR");
  expect(findReference("NX-1")).toBeNull();
});
