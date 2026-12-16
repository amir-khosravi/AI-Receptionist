# 0001. Record architecture decisions

- Status: Accepted
- Date: 2026-12-16

## Context

The project is built to be handed to a client and to be discussed in technical
interviews. In both cases the question is rarely "what does it do" and almost
always "why is it built this way". That reasoning lived only in chat history and
commit messages.

## Decision

Keep Architecture Decision Records (Michael Nygard's format) in `docs/adr/`, one
Markdown file per decision, numbered, never edited after acceptance except to
mark them superseded.

## Alternatives considered

- A single design document — goes stale and hides when a decision changed.
- Wiki pages — live outside the repository and drift from the code they describe.
- Only PR descriptions — hard to find later and scattered across many PRs.

## Consequences

Every PR that changes a decision adds or supersedes an ADR in the same PR.
Reviewers and new contributors can read the decisions in order.

## Interview question this answers

"How do you document technical decisions?" — In ADRs next to the code: short,
versioned with the change that made them, and immutable so the history of why
is preserved.
