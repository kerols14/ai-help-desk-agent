"""
Automated tests. Run them with:  python -m pytest
Each test gets a fresh copy of the help desk database in a temporary folder.
The Claude agent is tested with a fake API client, so no API key or internet is needed.
"""
import json
import os
import sys
from types import SimpleNamespace

import anthropic
import httpx2 as httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import evaluate  # noqa: E402
from agent import helpdesk  # noqa: E402
from agent.knowledge_base import KnowledgeBase  # noqa: E402
from agent.triage import make_title, triage  # noqa: E402
from app import HERE, create_app  # noqa: E402

KB = KnowledgeBase(os.path.join(HERE, "knowledge-base"))


@pytest.fixture
def setup(tmp_path):
    db_path = str(tmp_path / "helpdesk.db")
    app = create_app(db_path, mode="offline")
    app.config["TESTING"] = True
    return app.test_client(), db_path


def chat(client, message, conversation_id=None, requester_id=1):
    r = client.post("/api/chat", json={"message": message, "requester_id": requester_id,
                                       "conversation_id": conversation_id})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def one(db_path, sql, *args):
    with helpdesk.open_db(db_path) as conn:
        return conn.execute(sql, args).fetchone()


# ----------------------------------------------------------------- knowledge base and triage
def test_search_finds_the_right_section():
    best = KB.search("my computer says the printer is offline")[0]
    assert best.article.slug == "02-printer-problems"
    assert best.section.heading == "Printer shows as offline"
    assert KB.search("") == [] and KB.search("hello") == []


def test_triage_uses_the_priority_matrix():
    assert triage("The internet is down at the whole front desk and we can't check patients in").priority == "Critical"
    assert triage("I'm locked out of my account").priority == "High"            # one person can't work
    assert triage("my second monitor says no signal").priority == "Medium"
    assert triage("Can you add the billing printer to my PC please").priority == "Low"


def test_security_incidents_are_raised():
    t = triage("I clicked a link in a weird email and typed my password and now my files look strange")
    assert t.security_incident and t.priority == "Critical"
    assert any("Security" in r for r in t.reasons)
    assert triage("I got an email asking me to confirm my password").priority == "High"


def test_triage_accuracy_does_not_drop():
    """A regression guard: rule changes must not make the scores worse than what the README reports."""
    rows = evaluate.run(evaluate.load_cases(), KB)
    dev = evaluate.score([r for r in rows if r["split"] == "dev"])
    holdout = evaluate.score([r for r in rows if r["split"] == "holdout"])
    assert dev["category"] >= 0.95 and dev["priority"] >= 0.95
    assert holdout["category"] >= 0.90 and holdout["priority_within_one"] >= 0.95


def test_make_title():
    assert make_title("hi, the printer is jammed. I tried everything!") == "The printer is jammed"
    assert len(make_title("word " * 40)) <= 73


# ----------------------------------------------------------------- offline conversations
def test_self_help_fix_closes_without_a_ticket(setup):
    client, db_path = setup
    tickets_before = one(db_path, "SELECT COUNT(*) FROM tickets")[0]
    r = chat(client, "My computer says the printer is offline but it's on")
    assert "Printer shows as offline" in r["text"] and r["quick_replies"] == ["That fixed it", "Still not working"]
    r = chat(client, "That fixed it", r["conversation_id"])
    assert r["outcome"] == "self_solved" and r["ticket_id"] is None
    assert one(db_path, "SELECT COUNT(*) FROM tickets")[0] == tickets_before


def test_failed_fix_opens_a_triaged_ticket(setup):
    client, db_path = setup
    r = chat(client, "My computer says the printer is offline but it's on")
    r = chat(client, "No, it shows error 49 on the screen", r["conversation_id"])
    assert r["outcome"] == "ticket_created"
    t = one(db_path, """SELECT t.*, c.name AS category, p.name AS priority FROM tickets t
                        JOIN categories c USING (category_id) JOIN priorities p USING (priority_id)
                        WHERE ticket_id = ?""", r["ticket_id"])
    assert t["status"] == "New" and t["tech_id"] is None      # the help desk's rule: a person assigns it
    assert t["category"] == "Printer" and t["priority"] == "Medium"
    assert "error 49" in t["description"] and "Fix common printer problems" in t["description"]
    note = one(db_path, "SELECT note FROM ticket_updates WHERE ticket_id = ? AND author = ?",
               r["ticket_id"], helpdesk.AGENT_AUTHOR)["note"]
    assert "Suggested technician" in note and "Why:" in note


def test_follow_up_messages_become_ticket_notes(setup):
    client, db_path = setup
    r = chat(client, "We have a new dental assistant starting Monday please set up their account")
    assert r["outcome"] == "ticket_created"                  # a service request skips self-help
    chat(client, "Her name is Jamie Park and she needs the patient records system", r["conversation_id"])
    note = one(db_path, "SELECT note FROM ticket_updates WHERE ticket_id = ? ORDER BY update_id DESC", r["ticket_id"])
    assert "Jamie Park" in note["note"]


def test_critical_problems_skip_troubleshooting_and_go_to_tier_2(setup):
    client, db_path = setup
    r = chat(client, "The internet is down at the whole front desk and we can't check patients in")
    assert r["outcome"] == "ticket_created" and r["insight"]["ticket"]["priority"] == "Critical"
    assert r["insight"]["ticket"]["suggested_technician"]["tier"] == 2


def test_security_incident_gives_safety_steps_first(setup):
    client, _ = setup
    r = chat(client, "I clicked a link in a weird email and typed my password")
    assert r["text"].index("Disconnect from the network") < r["text"].index("ticket #")
    assert r["insight"]["ticket"]["category"] == "Email"
    assert r["insight"]["ticket"]["priority"] in ("High", "Critical")


def test_vague_message_gets_a_question_not_a_ticket(setup):
    client, _ = setup
    r = chat(client, "help")
    assert r["outcome"] == "open" and "tell me a bit more" in r["text"]
    r = chat(client, "my second monitor says no signal", r["conversation_id"])   # details add up
    assert "no signal" in r["text"].lower()


def test_users_only_see_their_own_tickets(setup):
    client, db_path = setup
    other = one(db_path, "SELECT ticket_id FROM tickets WHERE requester_id <> 1 LIMIT 1")["ticket_id"]
    r = chat(client, f"what's the status of ticket #{other}?")
    assert "can't find that ticket" in r["text"]
    mine = one(db_path, "SELECT ticket_id FROM tickets WHERE requester_id = 1 LIMIT 1")["ticket_id"]
    r = chat(client, f"status of ticket {mine}")
    assert f"Ticket #{mine}" in r["text"]


def test_messages_cannot_inject_html(setup):
    client, _ = setup
    r = chat(client, "<script>alert(1)</script> printer offline")
    assert "<script>" not in r["html"]
    with helpdesk.open_db(setup[1]) as conn:
        assert helpdesk.messages(conn, r["conversation_id"])[0]["content"].startswith("<script>")  # stored as typed


def test_bad_requests_are_rejected(setup):
    client, _ = setup
    assert client.post("/api/chat", json={"message": "", "requester_id": 1}).status_code == 400
    assert client.post("/api/chat", json={"message": "hi", "requester_id": 9999}).status_code == 400
    assert client.post("/api/chat", json={"message": "x" * 2001, "requester_id": 1}).status_code == 400
    assert client.post("/api/chat", data="not json").status_code == 400


def test_someone_else_cannot_continue_my_chat(setup):
    client, _ = setup
    r = chat(client, "my second monitor says no signal", requester_id=1)
    r2 = chat(client, "That fixed it", r["conversation_id"], requester_id=2)
    assert r2["conversation_id"] != r["conversation_id"]


# ----------------------------------------------------------------- pages and triage queue
def test_every_page_loads(setup):
    client, _ = setup
    chat(client, "My computer says the printer is offline")
    for url in ["/", "/console", "/console/1", "/triage", "/kb", "/kb?q=paper+jam",
                "/kb/02-printer-problems", "/api/health"]:
        assert client.get(url).status_code == 200, url
    assert client.get("/kb/nope").status_code == 404
    assert client.get("/console/999").status_code == 404


def test_approving_triage_follows_help_desk_rules(setup):
    client, db_path = setup
    ticket = one(db_path, "SELECT ticket_id FROM tickets WHERE status = 'New' AND tech_id IS NULL LIMIT 1")["ticket_id"]
    page = client.get("/triage").get_data(as_text=True)
    assert f"#{ticket}" in page
    r = client.post(f"/triage/{ticket}/approve", data={"tech_id": 4, "priority": "High"})
    assert r.status_code == 302
    t = one(db_path, "SELECT * FROM tickets WHERE ticket_id = ?", ticket)
    assert t["status"] == "In progress" and t["tech_id"] == 4 and t["first_response_at"]
    assert f"/triage/{ticket}/approve" not in client.get("/triage").get_data(as_text=True)
    assert client.post(f"/triage/{ticket}/approve", data={"tech_id": 99, "priority": "High"}).status_code == 302


# ----------------------------------------------------------------- Claude agent (fake API)
class Block(SimpleNamespace):
    def model_dump(self, **_):
        return {k: v for k, v in vars(self).items()}


class FakeClaude:
    """Plays back scripted responses and records every request, like the real SDK client would receive."""
    def __init__(self, script):
        self.script, self.requests = list(script), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs["messages"])))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def tool_use(id_, name, args):
    return SimpleNamespace(stop_reason="tool_use", content=[Block(type="tool_use", id=id_, name=name, input=args)])


def text(t):
    return SimpleNamespace(stop_reason="end_turn", content=[Block(type="text", text=t)])


def test_claude_agent_runs_tools_and_opens_a_ticket(tmp_path):
    fake = FakeClaude([
        tool_use("t1", "search_knowledge_base", {"query": "front desk printer jammed"}),
        tool_use("t2", "create_ticket", {"title": "Front desk printer jammed",
                                         "description": "Jammed, patients waiting.",
                                         "category": "Printer", "priority": "High", "steps_tried": ""}),
        text("I've opened ticket for you."),
    ])
    app = create_app(str(tmp_path / "db.sqlite"), mode="claude", claude_client=fake)
    r = app.test_client().post("/api/chat", json={"message": "front desk printer jammed, patients waiting",
                                                  "requester_id": 1}).get_json()
    assert r["outcome"] == "ticket_created" and not r["fell_back"]
    assert [s["tool"] for s in r["trace"]] == ["triage", "search_knowledge_base", "create_ticket"]
    # Each tool result went back to Claude in the next request, matched by id.
    last = fake.requests[-1]
    assert [m["role"] for m in last] == ["user", "assistant", "user", "assistant", "user"]
    assert last[-1]["content"][0]["tool_use_id"] == "t2"
    with helpdesk.open_db(str(tmp_path / "db.sqlite")) as conn:
        saved = json.loads(helpdesk.conversation(conn, r["conversation_id"])["api_messages"])
    assert saved[-1]["role"] == "assistant" and len(saved) == 6


def test_claude_agent_reports_bad_tool_input_as_an_error(tmp_path):
    fake = FakeClaude([
        tool_use("t1", "create_ticket", {"title": "x", "description": "y", "category": "Plumbing",
                                         "priority": "High", "steps_tried": ""}),
        text("Sorry, let me try again."),
    ])
    app = create_app(str(tmp_path / "db.sqlite"), mode="claude", claude_client=fake)
    r = app.test_client().post("/api/chat", json={"message": "sink broken", "requester_id": 1}).get_json()
    result = fake.requests[-1][-1]["content"][0]
    assert result["is_error"] is True and "category" in result["content"]
    assert r["outcome"] == "open"


def test_falls_back_to_offline_when_claude_is_unreachable(tmp_path):
    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    # Claude opens a ticket, then the connection drops: that half-finished turn must be undone.
    fake = FakeClaude([
        tool_use("t1", "create_ticket", {"title": "Monitor", "description": "No signal", "category": "Hardware",
                                         "priority": "Medium", "steps_tried": ""}),
        error,
    ])
    db_path = str(tmp_path / "db.sqlite")
    app = create_app(db_path, mode="claude", claude_client=fake)
    before = one(db_path, "SELECT COUNT(*) FROM tickets")[0]
    r = app.test_client().post("/api/chat", json={"message": "my second monitor says no signal",
                                                  "requester_id": 1}).get_json()
    assert r["fell_back"] is True and "no signal" in r["text"].lower()
    assert one(db_path, "SELECT COUNT(*) FROM tickets")[0] == before
    assert r["outcome"] == "open"
