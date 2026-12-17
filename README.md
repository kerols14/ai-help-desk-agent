# AI Help Desk Agent

![AI Help Desk Agent: an IT support chat that fixes problems or opens a triaged ticket](docs/hero.jpg)

**An IT support chat for a small dental office.** An employee describes a problem in plain words. The
agent works out what kind of problem it is and how urgent it is, walks them through the right fix from
the knowledge base, and if that doesn't work it opens a ticket in my
[Help Desk Ticket System](https://github.com/kerols14/help-desk-ticket-system), already sorted, prioritized and routed to a technician.

It runs with **Claude** (Anthropic's AI model, using tool use) or fully **offline** with a rules engine
that uses the same tools. Offline is the default, so it runs in two minutes with no API key, no internet
and no cost: see the [quick start](#quick-start).

<p align="center"><img src="docs/demo.gif" width="880" alt="A printer problem goes from chat, to self-help steps, to a routed ticket"></p>
<p align="center"><sub>A printer problem: self-help first, then a ticket with a priority, deadlines and a technician. Real app, offline mode.</sub></p>

| What it shows | Where to look |
|---|---|
| Building an AI agent with tool use, and a fallback when the API is down | [`agent/claude_agent.py`](agent/claude_agent.py), [How it works](#how-it-works) |
| ITIL triage (impact × urgency) that is measured, not guessed: 93% on a frozen holdout | [Measuring the triage engine](#measuring-the-triage-engine) |
| Help desk process: self-help first, SLAs, routing, security first aid | [What it does](#what-it-does) |
| Privacy and safety decisions (no cross-user lookups, HTML injection tests) | [Security and privacy decisions](#security-and-privacy-decisions) |

Part 2 of a three-project IT portfolio for the fictional **Riverbend Dental Group**, with
[Homelab in a Box](https://github.com/kerols14/homelab-in-a-box) (the office's servers) and [SOC Lite Monitor](https://github.com/kerols14/soc-lite-monitor)
(its security monitoring). Built with **Python, Flask, SQLite, the Claude API** and plain HTML, CSS and JavaScript.

The agent's steps show live while it works, then fold into one line:

![The agent's steps, shown live](docs/screenshots/chat-agent-steps.png)

## What it does

| | |
|---|---|
| **Chat with employees** | Understands problems written in everyday words ("my computer says the printer is offline"). Asks for details when a message is too vague. |
| **Searches the knowledge base** | 14 self-help articles. Finds the *section* that fits (e.g. "Printer shows as offline", not the whole printer article) and asks "Did that fix it?" |
| **Opens tickets in the real help desk** | If the fix didn't work, it creates a ticket in the help desk database with the problem, what was already tried, category, priority and a suggested technician. The ticket shows up in the help desk app straight away. |
| **Triage (sorting and prioritizing)** | Category plus an ITIL impact × urgency priority, with the reasons written down so a technician can check them. |
| **Knows when *not* to troubleshoot** | Outages that stop patient care, security incidents and requests that need a person (new hires, access, software licenses) go straight to a ticket. |
| **Security first aid** | "I clicked a link and typed my password" gets *disconnect from the network, leave the PC on* before anything else, and goes to the tier 2 technician. |
| **Ticket follow-up** | "What's the status of ticket 251?" and "my tickets". Extra details typed after a ticket exists are added to it as notes. |
| **Triage queue** | Every unassigned ticket in the help desk, sorted by the agent's priority, with a suggested technician. One click to approve and assign. |
| **Agent console** | How many problems were solved without a ticket, which articles actually work, ticket priority mix, knowledge gaps, and a full transcript of every chat with each step the agent took. |

| Self-help first | Security incident |
|---|---|
| ![Self-help](docs/screenshots/chat-self-help.png) | ![Security](docs/screenshots/chat-security.png) |

## How it works

```mermaid
flowchart LR
    U[Employee message] --> T[Triage<br/>category, impact, urgency]
    U --> K[Knowledge base search<br/>BM25 over article sections]
    T --> D{Urgent, security<br/>or needs a person?}
    K --> D
    D -- yes --> C[Create ticket]
    D -- no, article found --> F[Suggest fix<br/>'Did that fix it?']
    F -- fixed --> S[Closed, no ticket]
    F -- not fixed --> C
    C --> R[Route to technician<br/>tier, workload, track record]
    R --> H[(Help desk database<br/>shared with the help desk app)]
```

### The tools
Both agents can only act through six tools, defined in [`agent/tools.py`](agent/tools.py):
`search_knowledge_base`, `create_ticket`, `get_ticket_status`, `list_my_open_tickets`,
`add_note_to_ticket` and `mark_solved`. Every call is logged and shown in the chat's
**Behind the scenes** panel and in the console transcript.

### Claude mode
[`agent/claude_agent.py`](agent/claude_agent.py) is a tool-use loop on the Claude Messages API: send the conversation
and the tool list, run whatever tool Claude asks for, send the result back, and repeat until Claude
writes its reply. The tools have strict JSON schemas, so the category and priority can only be values
the help desk accepts. The rules engine still runs beside Claude as a second opinion, and if the two
disagree, the ticket's history says so.

I wrote the loop myself instead of using a hosted agent service because the tools read and write the
local help desk database, and the app must keep working with no internet.

If the API can't be reached, the key is rejected or the rate limit is hit, the app answers that message
with the offline agent, undoes anything Claude's tools did in that half-finished turn, and the chat says it fell back.

### Offline mode
- **Search** ([`agent/knowledge_base.py`](agent/knowledge_base.py)): BM25, the ranking formula behind many search engines,
  over article *sections*, with a small synonym list (wifi / wi-fi / wireless, PC / laptop / computer).
- **Category** ([`agent/triage.py`](agent/triage.py)): weighted keywords and phrases for each of the 7 help desk categories,
  plus a vote from the best knowledge base match. Confidence is higher when there's more evidence and a clear winner.
- **Priority:** the ITIL priority matrix most help desks use.

| Impact ↓ / Urgency → | High (work stopped) | Medium (slowed down) | Low (a request) |
|---|---|---|---|
| **High** (whole area, patient care) | Critical | High | Medium |
| **Medium** (a team or shared device) | High | Medium | Low |
| **Low** (one person) | High | Medium | Low |

Security incidents are always raised to at least High, and to Critical when there are signs the
account or PC is already compromised.

### Technician routing
[`suggest_technician`](agent/helpdesk.py) sends Critical tickets and security incidents to tier 2. Everything
else goes to the tier 1 technician with the lightest open workload, with credit for how many tickets
of that category they've solved and how often they met the SLA target. It's one SQL query with a
`LEFT JOIN` so technicians with no history in a category still count.

### It respects the help desk's rules
Agent tickets are created exactly like the help desk's own form: status **New**, no technician. The
agent *suggests* a technician in the ticket history, but a person approves it in the triage queue, which
is what starts the SLA "first response" clock. The agent only adds two tables to the help desk database
([`sql/agent_schema.sql`](sql/agent_schema.sql)) and never changes the help desk's own tables.

## Measuring the triage engine

I don't trust a classifier I haven't measured, so [`eval/triage_cases.csv`](eval/triage_cases.csv) has
**160 hand-written help desk messages** with the category and priority a technician would pick.

```
python evaluate.py --details
```

| Set | Cases | Category correct | Priority correct | Priority within one level |
|---|---|---|---|---|
| dev (used while writing the rules) | 130 | 98% | 98% | 100% |
| **holdout (never used for tuning)** | 30 | **93%** | **93%** | **100%** |

How I kept the holdout honest: each holdout is written *before* the rule changes it measures, then run
once and frozen. When I learn from a holdout's misses, those cases move into the dev set and a brand-new
holdout is written. Three rounds so far:

| Round | Holdout priority correct | What changed after it |
|---|---|---|
| 1 | 63% | first rules |
| 2 | 73% | scope words ("every computer in the building"), "can't log into anything", blue-screen loops, scare-tactic phishing, former staff who still have access |
| **3 (current)** | **93%** | frozen; its 4 misses are listed by `--details` |

The table at the top shows round 3. Every priority miss is at most one level off, and a technician
confirms priority in the triage queue anyway. Rules only know the phrasing they were taught, which is
why Claude mode exists: `python evaluate.py --claude` scores Claude on the same 160 cases (needs an API
key), so the two can be compared on equal terms.

## Quick start

You need **Python 3.10 or newer** and the [Help Desk Ticket System](https://github.com/kerols14/help-desk-ticket-system) folder
**next to this one** (the agent uses the help desk's database, and builds it on the first run).

**Windows (PowerShell)**

```powershell
cd ai-help-desk-agent
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python seed_demo.py      # optional: 28 sample chats so the console has data
.venv\Scripts\python app.py
```

**macOS / Linux**

```bash
cd ai-help-desk-agent
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python seed_demo.py        # optional
.venv/bin/python app.py
```

Then open <http://127.0.0.1:5001>. The commands call the virtual environment's Python directly, so there is
no "activate" step for PowerShell's script policy to block. If `py` isn't found (Python from the Microsoft
Store), use `python` instead. To click through to tickets, also start the help desk in another window
(`cd ..\help-desk-ticket-system` then `python app.py`, which runs on port 5000).

### Turn on Claude mode
Get an API key from the [Claude Console](https://console.anthropic.com), then:

```powershell
$env:ANTHROPIC_API_KEY = "sk-ant-..."     # macOS/Linux: export ANTHROPIC_API_KEY=sk-ant-...
.venv\Scripts\python app.py                 # macOS/Linux: .venv/bin/python app.py
```

The badge in the top right switches to **Claude mode**. Settings (all optional):

| Variable | Default | What it does |
|---|---|---|
| `AGENT_MODE` | `auto` | `auto` (Claude if a key is set), `claude` or `offline` |
| `CLAUDE_MODEL` | `claude-opus-5-5` | The Claude model to use |
| `HELPDESK_DIR` | `../help-desk-ticket-system` | Where the help desk project is |
| `HELPDESK_DB` | `<HELPDESK_DIR>/helpdesk.db` | The shared database file |
| `HELPDESK_URL` | `http://127.0.0.1:5000` | Where ticket links point |

### Run the tests

```powershell
.venv\Scripts\python -m pytest            # macOS/Linux: .venv/bin/python -m pytest
```

20 tests cover search, triage, every chat path (fixed, not fixed, urgent, security, vague, follow-up
notes), privacy (you can't look up someone else's ticket), HTML injection, the triage queue following
the help desk's rules, and an accuracy floor so a rule change can't quietly make triage worse.
Claude mode is tested with a simulated API client: the tool loop, error handling for bad tool input,
and falling back to offline mode when the API is down.

The code passes `ruff check .` (settings in [`pyproject.toml`](pyproject.toml)). A GitHub Actions workflow,
[`.github/workflows/ci.yml`](.github/workflows/ci.yml), runs the lint and the tests on **Windows and Linux**
with Python 3.10 and 3.13. I've run the tests locally on Python 3.10 and 3.13 on Linux; the Windows run
happens once the project is pushed to GitHub.

## Security and privacy decisions

- **Tools act as the signed-in person.** The model never chooses whose tickets it reads or writes, so
  a cleverly worded message can't make it show someone else's tickets.
- **Nothing the user types becomes HTML.** Replies are escaped before Markdown is rendered.
- **Never asks for passwords**, and reminds users under the message box.
- **Database writes are parameterized** (no SQL built from user text).
- The demo "signed in as" menu stands in for real sign-in. A real deployment would use the company's
  single sign-on and take the user from the login session.

## Project structure

```
app.py                     web pages and the chat API
agent/knowledge_base.py    loads the articles, BM25 search
agent/triage.py            category, ITIL priority matrix, security rules, ticket titles
agent/tools.py             the six tools both agents use, and the trace
agent/offline_agent.py     the rules-based conversation (no API key needed)
agent/claude_agent.py      the Claude tool-use loop
agent/helpdesk.py          reads/writes the help desk database, technician routing
knowledge-base/            14 self-help articles (Markdown)
sql/agent_schema.sql       the agent's 2 extra tables
sql/console.sql            the console's report queries
eval/triage_cases.csv      160 labeled test messages
evaluate.py                scores the triage engine (and Claude, with --claude)
seed_demo.py               sample chats for the console
tests/test_agent.py        20 automated tests
pyproject.toml             lint and test settings
.github/workflows/ci.yml   lint and tests on Windows and Linux
```

## More screenshots

| | |
|---|---|
| ![Chat that ends in a ticket](docs/screenshots/chat-ticket.png) | ![Welcome screen](docs/screenshots/chat-welcome.png) |
| **A chat that ends in a ticket** | **The welcome screen** |
| ![Console](docs/screenshots/console.png) | ![Triage queue](docs/screenshots/triage-queue.png) |
| **Agent console** | **Triage queue** |
| ![Conversation](docs/screenshots/conversation.png) | ![Knowledge base](docs/screenshots/knowledge-base.png) |
| **A chat transcript with the agent's steps** | **Knowledge base search** |

## Ideas for next steps

- Real sign-in (Microsoft Entra ID) instead of the "chatting as" menu.
- Let technicians rate the agent's triage in the queue, and track agreement over time.
- Turn the console's "knowledge gaps" into draft articles for a technician to review.
- Reply in the help desk when a ticket changes ("your ticket was resolved"), through email or Teams.
