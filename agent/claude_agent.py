"""
The Claude agent: the same help desk tools, but Claude decides what to do next.

This is a standard tool-use loop on the Claude Messages API:
  send the conversation + tool list -> Claude answers or asks to run a tool -> we run it and
  send the result back -> repeat until Claude writes its reply.

The loop runs here (not on a hosted agent service) because the tools read and write the
local help desk database and the app has to keep working offline.
"""
import json
import os

import anthropic

from . import helpdesk
from .offline_agent import FEEDBACK_REPLIES, NEW_REQUEST
from .tools import AgentReply, Toolbox
from .triage import CATEGORIES, PRIORITIES

MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
MAX_STEPS = 8

SYSTEM_PROMPT = """You are the IT help desk assistant for Riverbend Dental Group, a dental office.
Employees chat with you about IT problems. You work like a friendly, efficient tier 1 technician.

How to handle a problem:
1. Search the knowledge base before suggesting any fix, and only suggest steps that the articles
   contain. Give the relevant steps (not the whole article), link the article as
   [Title](/kb/slug), and ask whether it fixed the problem.
2. If the user says the fix worked, call mark_solved. No ticket is needed.
3. Open a ticket with create_ticket when the fix didn't work, when no article fits, when it needs
   a person (new hires, access, software purchases, hardware replacement, removing a leaver's
   access) or when it's urgent. Don't make urgent cases troubleshoot first.
4. If the problem is unclear, ask one short question (device, error message, who is affected)
   before opening a ticket.

Priority (the help desk's rules):
- Critical: patient care or a whole team/area is stopped (front desk offline, an operatory's X-ray PC down,
  office-wide outage).
- High: one person can't work, an account is locked or must be removed today, or a possible security issue.
- Medium: work is slowed down or something is broken but there's a workaround.
- Low: a request or small annoyance (install software, add a printer, access to a folder).

Security: if someone clicked a link, opened an attachment or entered a password from a suspicious
email, tell them first to disconnect from the network and leave the computer on, then open a High
or Critical ticket in the Email category. Never ask for anyone's password.

Ticket titles are short, like a technician would write ("Front desk printer jammed"). The ticket
description should say what's wrong, who is affected, any error message, and what was tried.

After a ticket exists, add new details from the user with add_note_to_ticket. Tell the user the
ticket number. Reply in short, plain Markdown: a few sentences or a short numbered list."""

TOOLS = [
    {
        "name": "search_knowledge_base",
        "description": "Search the IT knowledge base of self-help articles. Returns the best matching "
                       "article sections with their steps, a relevance score and whether it's a good match.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "The problem in a few words."}},
            "required": ["query"], "additionalProperties": False,
        },
    },
    {
        "name": "create_ticket",
        "description": "Open a help desk ticket for the signed-in employee. Returns the ticket number, the "
                       "SLA targets for its priority and the technician it was routed to.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short title, under 70 characters."},
                "description": {"type": "string", "description": "What's wrong, who is affected, error messages."},
                "category": {"type": "string", "enum": CATEGORIES},
                "priority": {"type": "string", "enum": PRIORITIES},
                "steps_tried": {"type": "string", "description": "Self-help steps already tried, or empty."},
            },
            "required": ["title", "description", "category", "priority", "steps_tried"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_ticket_status",
        "description": "Look up one of the signed-in employee's tickets by number.",
        "strict": True,
        "input_schema": {
            "type": "object", "properties": {"ticket_id": {"type": "integer"}},
            "required": ["ticket_id"], "additionalProperties": False,
        },
    },
    {
        "name": "list_my_open_tickets",
        "description": "List the signed-in employee's open tickets.",
        "strict": True,
        "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    },
    {
        "name": "add_note_to_ticket",
        "description": "Add details from the employee to one of their tickets.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"ticket_id": {"type": "integer"}, "note": {"type": "string"}},
            "required": ["ticket_id", "note"], "additionalProperties": False,
        },
    },
    {
        "name": "mark_solved",
        "description": "Record that a knowledge base article solved the problem, so no ticket is needed.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"article_slug": {"type": "string", "description": "The slug of the article that helped."}},
            "required": ["article_slug"], "additionalProperties": False,
        },
    },
]


class ClaudeUnavailable(Exception):
    """Raised when the API can't be used, so the app can answer with the offline agent instead."""


class ClaudeAgent:
    mode = "claude"

    def __init__(self, kb, client=None):
        self.kb = kb
        self.client = client or anthropic.Anthropic()

    def respond(self, conn, conv, message):
        tools = Toolbox(conn, self.kb, conv["requester_id"], conv["conversation_id"], "claude")
        who = helpdesk.requester(conn, conv["requester_id"])
        system = SYSTEM_PROMPT + (f"\n\nYou are talking with {who['full_name']} from the {who['department']} "
                                  f"department. Knowledge base articles: "
                                  + "; ".join(f"{a.slug} ({a.title})" for a in self.kb.articles))
        history = json.loads(conv["api_messages"] or "[]")
        history.append({"role": "user", "content": message})

        # The rules engine's triage is shown beside Claude's work as a second opinion.
        user_text = " ".join(m["content"] for m in history if m["role"] == "user" and isinstance(m["content"], str))
        rules = tools.triage(user_text, self.kb.search(user_text))
        if not conv["first_message"]:
            helpdesk.update_conversation(conn, conv["conversation_id"], first_message=message,
                                         category=rules.category, priority=rules.priority,
                                         confidence=rules.confidence)

        response = None
        for _ in range(MAX_STEPS):
            response = self._call(system, history)
            if response.stop_reason == "refusal":
                history.pop()                      # keep the saved conversation valid
                helpdesk.update_conversation(conn, conv["conversation_id"], api_messages=json.dumps(history))
                return AgentReply(text="Sorry, I can't help with that here. Please open a ticket from the "
                                       "help desk site, or call the help desk.",
                                  insight=tools.insight, trace=tools.trace)
            history.append({"role": "assistant",
                            "content": [b.model_dump(mode="json", exclude_none=True) for b in response.content]})
            if response.stop_reason == "pause_turn":
                continue
            calls = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason != "tool_use" or not calls:
                break
            history.append({"role": "user", "content": [self._run_tool(tools, c, rules) for c in calls]})

        helpdesk.update_conversation(conn, conv["conversation_id"], api_messages=json.dumps(history))
        text = "\n\n".join(b.text for b in response.content if b.type == "text").strip()
        used = {step["tool"] for step in tools.trace}
        fresh = helpdesk.conversation(conn, conv["conversation_id"])
        if "create_ticket" in used or "mark_solved" in used or fresh["state"] == "ticket_open":
            quick = [NEW_REQUEST]
        elif "search_knowledge_base" in used:
            quick = FEEDBACK_REPLIES
            helpdesk.update_conversation(conn, conv["conversation_id"], state="awaiting_feedback")
        else:
            quick = []
        return AgentReply(text=text or "Sorry, I didn't catch that. Could you say it another way?",
                          quick_replies=quick, insight=tools.insight, trace=tools.trace)

    def _call(self, system, history):
        try:
            return self.client.beta.messages.create(
                model=MODEL,
                max_tokens=16000,
                system=system,
                tools=TOOLS,
                messages=history,
                output_config={"effort": "low"},          # a chat assistant: fast and short
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",                      # if a safety check declines, retry on a fallback model
            )
        except anthropic.AuthenticationError as e:
            raise ClaudeUnavailable("the API key was rejected") from e
        except anthropic.RateLimitError as e:
            raise ClaudeUnavailable("the API rate limit was reached") from e
        except anthropic.APIStatusError as e:
            raise ClaudeUnavailable(f"the API returned an error ({e.status_code})") from e
        except anthropic.APIConnectionError as e:
            raise ClaudeUnavailable("the API couldn't be reached") from e

    @staticmethod
    def _run_tool(tools, call, rules):
        args = call.input
        try:
            if call.name == "search_knowledge_base":
                found, _ = tools.search_knowledge_base(args["query"])
                result = found or "No articles matched."
            elif call.name == "create_ticket":
                result = tools.create_ticket(args["title"], args["description"], args["category"],
                                             args["priority"], args.get("steps_tried", ""), rules_triage=rules)
            elif call.name == "get_ticket_status":
                result = (tools.get_ticket_status(args["ticket_id"])
                          or "No ticket with that number belongs to this user.")
            elif call.name == "list_my_open_tickets":
                result = tools.list_my_open_tickets()
            elif call.name == "add_note_to_ticket":
                result = "Note added." if tools.add_note_to_ticket(args["ticket_id"], args["note"]) \
                    else "That ticket doesn't belong to this user."
            elif call.name == "mark_solved":
                tools.mark_solved(args.get("article_slug"))
                result = "Recorded as solved with self-help."
            else:
                raise ValueError(f"Unknown tool {call.name}")
            return {"type": "tool_result", "tool_use_id": call.id, "content": json.dumps(result, default=str)}
        except (ValueError, KeyError, TypeError) as e:
            return {"type": "tool_result", "tool_use_id": call.id, "content": f"Error: {e}", "is_error": True}


TRIAGE_SCHEMA = {
    "type": "object",
    "properties": {"category": {"type": "string", "enum": CATEGORIES},
                   "priority": {"type": "string", "enum": PRIORITIES}},
    "required": ["category", "priority"],
    "additionalProperties": False,
}


def classify_with_claude(client, message):
    """Category and priority for one message, chosen by Claude. Used by evaluate.py --claude."""
    rules = SYSTEM_PROMPT.split("Priority (the help desk's rules):")[1].split("Security:")[0]
    response = client.messages.create(
        model=MODEL,
        max_tokens=1024,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": TRIAGE_SCHEMA}},
        system="Classify this IT help desk message for Riverbend Dental Group. Priority rules:" + rules,
        messages=[{"role": "user", "content": message}],
    )
    if response.stop_reason == "refusal":
        return None
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)
