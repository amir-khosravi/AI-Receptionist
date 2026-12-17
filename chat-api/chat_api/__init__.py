"""Web chat backend for the AI receptionist.

The browser talks only to this service. It owns the conversation session, validates and
rate-limits input, adds the trusted date context, and relays the turn to the Foundry agent.
It holds no booking logic: the agent acts only through the MCP tools on the Functions app.
"""
