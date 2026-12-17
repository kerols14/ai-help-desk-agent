"""
The agent's tools: the only actions it can take in the help desk.

Both agents use the same tools. The Claude agent decides when to call them; the offline agent
calls them from fixed rules. Every call is written to a trace so the console can show exactly
what the agent did and why.

Safety: the tools always act as the signed-in employee. The model never chooses whose ticket it
reads or writes, so a chat message can't trick it into showing someone else's tickets.
"""
from dataclasses import dataclass, field

from . import helpdesk
from .triage import CATEGORIES, PRIORITIES, triage


@dataclass
class AgentReply:
    text: str                                   # Markdown shown in the chat
    quick_replies: list = field(default_factory=list)
    insight: dict = field(default_factory=dict)  # what the side panel shows
    trace: list = field(default_factory=list)    # tool calls, in order
    fell_back: bool = False                      # Claude was unavailable, the offline agent answered

    def to_dict(self):
        return {"text": self.text, "quick_replies": self.quick_replies, "insight": self.insight,
                "trace": self.trace, "fell_back": self.fell_back}


class Toolbox:
    def __init__(self, conn, kb, requester_id, conversation_id, mode):
        self.conn = conn
        self.kb = kb
        self.requester_id = requester_id
        self.conversation_id = conversation_id
        self.mode = mode
        self.trace = []
        self.insight = {}

    def _log(self, tool, args, summary):
        self.trace.append({"tool": tool, "input": args, "result": summary})

    # -------------------------------------------------------------- tools
    def search_knowledge_base(self, query, category=None):
        results = self.kb.search(query, limit=3, category=category)
        found = [r.to_dict() for r in results]
        for r in found:
            r["good_match"] = r["score"] >= self.kb.GOOD_MATCH
        self.insight["articles"] = [{k: r[k] for k in ("slug", "title", "section", "score", "good_match")}
                                    for r in found]
        self._log("search_knowledge_base", {"query": query},
                  ", ".join(f"{r['title']} › {r['section']} ({r['score']})" for r in found) or "no matches")
        return found, results

    def triage(self, text, kb_results=()):
        t = triage(text, kb_results)
        self.insight["triage"] = t.to_dict()
        self._log("triage", {"text": text[:200]},
                  f"{t.category} · {t.priority} · confidence {t.confidence:.0%}")
        return t

    def create_ticket(self, title, description, category, priority, steps_tried="", rules_triage=None):
        if category not in CATEGORIES:
            raise ValueError(f"category must be one of {CATEGORIES}")
        if priority not in PRIORITIES:
            raise ValueError(f"priority must be one of {PRIORITIES}")
        rules_triage = rules_triage or triage(description)
        suggestion = helpdesk.suggest_technician(self.conn, category, priority, rules_triage.security_incident)
        note = f"Triage ({'Claude' if self.mode == 'claude' else 'rules engine'}): {category}, {priority}."
        if self.mode == "claude" and (rules_triage.priority != priority or rules_triage.category != category):
            note += f" Rules engine second opinion: {rules_triage.category}, {rules_triage.priority}."
        if self.mode != "claude":
            note += " Why: " + "; ".join(rules_triage.reasons) + "."
        full_description = description.strip()
        if steps_tried:
            full_description += f"\n\nSelf-help already tried: {steps_tried}"
        ticket_id = helpdesk.create_ticket(self.conn, self.requester_id, title, full_description,
                                           category, priority, note, suggestion)
        pri = helpdesk.priority_row(self.conn, priority)
        ticket = {"ticket_id": ticket_id, "title": title, "category": category, "priority": priority,
                  "response_hours": pri["response_hours"], "resolve_hours": pri["resolve_hours"],
                  "suggested_technician": suggestion}
        self.insight["ticket"] = ticket
        helpdesk.update_conversation(self.conn, self.conversation_id, outcome="ticket_created",
                                     ticket_id=ticket_id, category=category, priority=priority,
                                     state="ticket_open")
        self._log("create_ticket", {"title": title, "category": category, "priority": priority},
                  f"ticket #{ticket_id}, suggested {suggestion['name'] if suggestion else 'nobody'}")
        return ticket

    def get_ticket_status(self, ticket_id):
        t = helpdesk.ticket_for_requester(self.conn, int(ticket_id), self.requester_id)
        self._log("get_ticket_status", {"ticket_id": ticket_id},
                  f"{t['status']}" if t else "not found for this user")
        if t:
            self.insight["status_lookup"] = t
        return t

    def list_my_open_tickets(self):
        rows = helpdesk.open_tickets_for_requester(self.conn, self.requester_id)
        self._log("list_my_open_tickets", {}, f"{len(rows)} open")
        return rows

    def add_note_to_ticket(self, ticket_id, note):
        ok = helpdesk.add_note(self.conn, int(ticket_id), self.requester_id, note)
        self._log("add_note_to_ticket", {"ticket_id": ticket_id}, "added" if ok else "not allowed")
        return ok

    def mark_solved(self, article_slug=None):
        helpdesk.update_conversation(self.conn, self.conversation_id, outcome="self_solved",
                                     state="closed", article_slug=article_slug)
        self._log("mark_solved", {"article": article_slug}, "solved with self-help, no ticket needed")
        self.insight["solved"] = True
        return True


def sla_sentence(ticket):
    def hours(h):
        h = float(h)
        return f"{int(h)} hour{'s' if h != 1 else ''}" if h < 48 else f"{int(h // 24)} days"
    return (f"a technician will respond within **{hours(ticket['response_hours'])}**, "
            f"with a target fix within **{hours(ticket['resolve_hours'])}**")
