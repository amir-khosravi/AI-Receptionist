# Run a real booking from your computer

The backend runs on your computer in Docker. The AI agent (Azure), the calendar (Outlook) and the
technician's messages (WhatsApp) are the real services. Nothing is deployed.

```
chat page (your computer) ──► Foundry agent (Azure) ──► ngrok tunnel ──► booking backend (your computer)
                                                             ▲                    │            │
        your phone (WhatsApp) ──► Meta ──────────────────────┘                    ▼            ▼
              ▲                                                                Outlook    Meta ──► your phone
```

Commands are for PowerShell on Windows, from the repository folder; they are the same on macOS and Linux.
Every step can be repeated. Secrets are typed into the script, which keeps them in `.env.live`. That file is
git-ignored: never share it.

## 1. Install the tools (once)

```powershell
winget install Git.Git Docker.DockerDesktop astral-sh.uv Microsoft.AzureCLI
```

Restart the computer, open Docker Desktop once, then in a new PowerShell window:

```powershell
git clone https://github.com/amir-khosravi/AI-Receptionist
cd AI-Receptionist
uv sync
```

## 2. Create the accounts (once)

**ngrok** (free): sign up at <https://dashboard.ngrok.com>. Keep two values: *Your Authtoken*, and the domain
under *Domains*.

**Meta** (free test number):

1. At <https://developers.facebook.com/apps> choose *Create app* and the use case *Connect with customers
   through WhatsApp*. Create a business portfolio if it asks for one.
2. Open *WhatsApp > API Setup*. Keep the *Phone number ID* and the *WhatsApp Business Account ID*.
3. Under *To*, add your own mobile number and confirm it with the code you receive.
4. Generate an access token and keep it. It is temporary; when it expires, generate a new one, then repeat `init` and `start`.
5. Send the test message to your phone and **reply to it** with anything. Your reply opens the 24-hour window in
   which the technician's messages can reach you. If more than a day passes, write to that number again.
6. Open *App settings > Basic*. Keep the *App ID* and the *App secret*.

## 3. Enter the settings

```powershell
uv run scripts/live_local.py init
```

## 4. Azure

```powershell
az login
uv run scripts/live_local.py azure
```

This checks that the subscription may use `gpt-5-mini`, and stops before creating anything if it may not. Then it
creates one Foundry project in the resource group `rg-ai-receptionist-local`. An idle project costs nothing; the model
is billed per token.

## 5. Start and connect

```powershell
uv run scripts/live_local.py start      # the first start downloads about 1 GB
uv run scripts/live_local.py outlook    # sign in with the account that owns the calendar
uv run scripts/live_local.py whatsapp
uv run scripts/live_local.py agent
uv run scripts/live_local.py check
```

`outlook` creates the three technician calendars if they are missing. `check` tests every connection and names
the step to repeat if one fails.

## 6. Make a booking

```powershell
uv run scripts/live_local.py chat
```

1. Open <http://localhost:8787> and ask for a plumber on a weekday. Use a Toronto address and a postal code
   starting with `M`, for example `M1B 2K3`. All times are Toronto time.
2. For the customer's phone, give your own number with `+` and the country code to receive the customer's
   messages too. Messages to any number but yours are only recorded, never sent.
3. Keep the `NX-…` reference. The job arrives on WhatsApp. Reply with a time inside the window, such as `5:30 PM`.
4. In the chat, ask for the status, then accept the time.
5. The booking is in Outlook, in that technician's calendar.

Do not reply `STOP` unless you mean it: it opts the technicians out until the next `start`.

## Stop, and clean up

```powershell
uv run scripts/live_local.py stop
az group delete -n rg-ai-receptionist-local     # removes everything step 4 created in Azure, except the app registration
```

## When something fails

| What you see | What to do |
|---|---|
| `too little quota for gpt-5-mini` | the subscription cannot use the model yet; see *Quotas* in the Foundry portal |
| `check`: WhatsApp token, code 190 | the token expired: generate a new one, then `init` and `start` |
| No message on the phone | write anything to the test number to reopen the 24-hour window, then make a new request |
| `check`: tunnel fails, the computer's own check passes | `docker logs ai-receptionist-live-tunnel-1` |
| The agent says it cannot reach live information | `check`, then `docker logs ai-receptionist-live-functions-1` |
