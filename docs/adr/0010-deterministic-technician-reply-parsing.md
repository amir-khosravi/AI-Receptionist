# 0010. Parse technician replies deterministically and ask back when unclear

- Status: Accepted
- Date: 2026-12-16

## Context

Technicians answer the job SMS in free text. The regex parser took the first
time it found and had no idea of the requested window. Reproduced mistakes:
"Can't do 5, 7 works" proposed 5 PM; "ok 9" proposed 9 AM for a 4–8 PM window;
"Yes 10am tomorrow" proposed today; "Not available" was read as an accept. An
unclear reply was only logged, so the request waited 30 minutes for the timeout.

## Decision

Keep the parser deterministic (no LLM reads inbound SMS) and make it precise:

- the last time written wins, and a negated time ("can't do 5", "5 doesn't work")
  is dropped;
- a bare hour is read inside the requested window ("7" in 4–8 PM is 7 PM);
- a time outside the window, or on another day ("tomorrow", a weekday name), is
  never proposed: the result is `unknown` with a note;
- decline words are removed before looking for accept words; a reply with both
  is `unknown`.

When the result is `unknown` the technician gets a short clarification SMS
("Reply YES for …, a time in that window, or NO"), at most `MAX_CLARIFICATIONS`
(2) per request so a confused exchange cannot become a paid SMS loop. Parsing is
property-tested with Hypothesis: it never raises and never proposes a time
outside the window.

## Alternatives considered

- An LLM with structured output — handles more phrasing, but a text from outside
  would reach a model in a system whose other model can call tools; it costs per
  message and is not reproducible. It stays an option behind the same server-side
  validation if real replies show the rules are not enough.
- Strict commands only ("reply 1, 2 or 3") — robust, but technicians type what
  they type; the clarification text gets the same effect only when needed.

## Consequences

- Some valid but unusual replies now get a clarification instead of a guess. That
  is the intended trade: a question costs one SMS, a wrong booking costs a visit.
- `interpret_reply` takes the reply date (`today`) so relative days work.

## Interview question this answers

"Why not use the LLM to read the technician's reply?" — Because inbound SMS is
untrusted input, and in this system nothing untrusted reaches a model that can
act. A small rule set plus a clarification text covers real replies, is free,
cannot be prompt-injected, and is tested with properties, not just examples.
