"""
The offline agent: a rules-based help desk assistant that needs no API key and no internet.

It follows the same playbook a tier 1 technician uses:
  1. Understand the problem (triage: category, priority, is it a security incident?).
  2. If it's urgent, a security incident or a request that needs a person, open a ticket now.
  3. Otherwise suggest the best knowledge base fix and ask if it worked.
  4. Fixed -> close the chat with no ticket. Not fixed -> open a ticket with what was tried.

The conversation's position in this playbook is saved as its `state`:
  start -> awaiting_feedback -> closed (solved)  or  -> ticket_open
"""
import re
from datetime import datetime

from . import helpdesk
from .knowledge_base import tokenize
from .tools import AgentReply, Toolbox, sla_sentence
from .triage import make_title

YES = re.compile(r"\b(yes|yep|yeah|yup|fixed|worked|works( now)?|that did it|solved|all good|perfect|great)\b", re.I)
NO = re.compile(r"\b(no|not|nope|still|didn't|did not|doesn't|does not|not working|same|nothing|ticket|broken)\b", re.I)
STATUS = re.compile(r"\bticket\s*#?\s*(\d+)\b|#(\d+)\b", re.I)
MY_TICKETS = re.compile(r"\b(status|update)s? (of|on) my (ticket|request)s?\b"
                        r"|\bmy (open )?tickets\b|\bany updates?\b", re.I)
GREETING = re.compile(r"^\s*(hi|hello|hey|good (morning|afternoon)|thanks|thank you)[\s!.,]*$", re.I)

FEEDBACK_REPLIES = ["That fixed it", "Still not working"]
NEW_REQUEST = "Start a new request"


class OfflineAgent:
    mode = "offline"

    def __init__(self, kb):
        self.kb = kb

    def respond(self, conn, conv, message):
        tools = Toolbox(conn, self.kb, conv["requester_id"], conv["conversation_id"], "offline")
        state = conv["state"]

        # Questions about existing tickets work at any point in the chat.
        if STATUS.search(message) or MY_TICKETS.search(message):
            return self._status(tools, message)
        if state == "awaiting_feedback":
            return self._feedback(tools, conv, message)
        if state == "ticket_open":
            return self._follow_up(tools, conv, message)
        return self._new_problem(tools, conv, message)

    # ------------------------------------------------------------------ steps
    def _new_problem(self, tools, conv, message):
        if GREETING.match(message):
            return self._reply(tools, "Hi! Tell me what's going on, like *“my account is locked”* or "
                                      "*“the printer says offline”*, and I'll help you fix it or open a ticket.")
        # Earlier messages in a vague chat are combined, so details add up.
        text = f"{conv['first_message']} {message}".strip() if conv["first_message"] else message
        helpdesk.update_conversation(tools.conn, conv["conversation_id"], first_message=text)

        found, results = tools.search_knowledge_base(text)
        t = tools.triage(text, results)
        best = results[0] if results and results[0].score >= self.kb.GOOD_MATCH else None

        # Too little to go on: ask for details before guessing.
        if len(tokenize(text)) < 3 and t.confidence < 0.45 and not best:
            return self._reply(tools, "I want to get this to the right place. Can you tell me a bit more? "
                                      "For example: **which device or program**, **what you see** "
                                      "(an error message helps a lot), and **whether anyone else has the problem**.")
        helpdesk.update_conversation(tools.conn, conv["conversation_id"], category=t.category,
                                     priority=t.priority, confidence=t.confidence)

        if t.security_incident and t.priority in ("Critical", "High") and re.search(
                r"clicked|typed|entered|opened|ransom|encrypted|hacked|virus|malware|spam from me", text, re.I):
            return self._security_ticket(tools, text, t)
        if t.priority == "Critical":
            return self._ticket(tools, text, t, best,
                                lead="This is affecting patient care or a whole area, so I'm not going to make "
                                     "you troubleshoot. ")
        if t.service_request:
            return self._ticket(tools, text, t, best,
                                lead="This needs a technician (and sometimes a manager's approval), so I've "
                                     "sent it straight to the team. ")
        if best is None:
            return self._ticket(tools, text, t, None,
                                lead="I couldn't find a self-help article that fits, "
                                     "so a technician should look at it. ")

        helpdesk.update_conversation(tools.conn, conv["conversation_id"], state="awaiting_feedback",
                                     article_slug=best.article.slug)
        area = t.category.lower() if t.confidence >= 0.4 else "problem"
        reply = (f"That sounds like a **{area}** issue. Here's what usually fixes it, from "
                 f"[{best.article.title}](/kb/{best.article.slug}):\n\n"
                 f"**{best.section.heading}**\n\n{best.section.body}\n\n"
                 "Give that a try. **Did it fix the problem?**")
        return self._reply(tools, reply, FEEDBACK_REPLIES)

    def _feedback(self, tools, conv, message):
        said_yes, said_no = YES.search(message), NO.search(message)
        if said_yes and not said_no:
            tools.mark_solved(conv["article_slug"])
            return self._reply(tools, "Great, glad that worked! I've closed this chat without a ticket. "
                                      "If it comes back, just tell me and I'll open one.", [NEW_REQUEST])
        # Anything else means it isn't fixed. Extra details go into the ticket.
        text = conv["first_message"]
        extra = message.strip()
        if extra and extra.lower().rstrip(".!") not in ("no", "nope", "still not working"):
            text += f"\n\nMore details from the user: {extra}"
        found, results = tools.search_knowledge_base(conv["first_message"])
        t = tools.triage(conv["first_message"] + " " + extra, results)
        article = self.kb.by_slug.get(conv["article_slug"])
        tried = f"“{article.title}” (didn't fix it)" if article else ""
        return self._ticket(tools, text, t, None, steps_tried=tried,
                            lead="Sorry that didn't do it. ")

    def _follow_up(self, tools, conv, message):
        if tools.add_note_to_ticket(conv["ticket_id"], message):
            return self._reply(tools, f"Thanks, I added that to **ticket #{conv['ticket_id']}** so the "
                                      "technician sees it. Anything else to add?", [NEW_REQUEST])
        return self._reply(tools, "I couldn't add that to the ticket. Please start a new request.", [NEW_REQUEST])

    def _status(self, tools, message):
        m = STATUS.search(message)
        if m:
            t = tools.get_ticket_status(m.group(1) or m.group(2))
            if not t:
                return self._reply(tools, "I can't find that ticket under your name. You can only look up "
                                          "tickets you submitted. Check the number, or ask me about *my tickets*.")
            return self._reply(tools, describe_ticket(t))
        rows = tools.list_my_open_tickets()
        if not rows:
            return self._reply(tools, "You don't have any open tickets right now. 🎉 What can I help with?")
        lines = "\n".join(f"- **#{r['ticket_id']}** {r['title']}: *{r['status']}*"
                          + (f", with {r['technician']}" if r["technician"] else "") for r in rows)
        return self._reply(tools, f"Here are your open tickets:\n\n{lines}\n\nAsk about one by number for details.")

    # ------------------------------------------------------------------ ticket helpers
    def _ticket(self, tools, text, t, best, lead="", steps_tried=""):
        ticket = tools.create_ticket(make_title(text.split("\n\n")[0]), text, t.category, t.priority,
                                     steps_tried=steps_tried, rules_triage=t)
        reply = lead + ticket_sentence(ticket)
        if best is not None:
            reply += (f"\n\nIn the meantime, this article may help: [{best.article.title}](/kb/{best.article.slug}) "
                      f"› *{best.section.heading}*.")
        reply += "\n\nAnything else the technician should know? Type it here and I'll add it to the ticket."
        return self._reply(tools, reply, [NEW_REQUEST])

    def _security_ticket(self, tools, text, t):
        ticket = tools.create_ticket("Security: " + make_title(text, limit=60), text, "Email", t.priority,
                                     rules_triage=t)
        reply = ("**This could be a security incident, so let's act fast. Please do this now:**\n\n"
                 "1. **Disconnect from the network**: turn off Wi-Fi or unplug the network cable. "
                 "Leave the computer **on**.\n"
                 "2. Don't type any more passwords on this computer.\n"
                 "3. If you entered your password somewhere, don't worry about resetting it yourself. "
                 "We'll do it and check your account.\n\n"
                 + ticket_sentence(ticket) + "\n\nYou did the right thing by reporting it quickly.")
        return self._reply(tools, reply, [NEW_REQUEST])

    def _reply(self, tools, text, quick_replies=()):
        return AgentReply(text=text, quick_replies=list(quick_replies), insight=tools.insight, trace=tools.trace)


def ticket_sentence(ticket):
    s = (f"I've opened **ticket #{ticket['ticket_id']}** for you: *{ticket['title']}*.\n\n"
         f"- **Priority:** {ticket['priority']}, so {sla_sentence(ticket)}\n"
         f"- **Category:** {ticket['category']}")
    tech = ticket.get("suggested_technician")
    if tech:
        s += f"\n- **Routed to:** {tech['name']} (tier {tech['tier']})"
    return s


def describe_ticket(t):
    s = f"**Ticket #{t['ticket_id']}: {t['title']}**\n\n- **Status:** {t['status']}\n- **Priority:** {t['priority']}"
    s += f"\n- **Technician:** {t['technician'] or 'not assigned yet'}"
    if t["status"] == "Resolved":
        s += f"\n- **Fix:** {t['resolution']}"
    else:
        s += f"\n- **Target fix by:** {pretty_time(t['due_at'])}"
    if t.get("last_update"):
        s += f"\n- **Latest update:** {t['last_update']['note']} *({t['last_update']['author']})*"
    return s


def pretty_time(value):
    """'2026-12-16 14:30:00' -> 'Wed Dec 16, 2:30 PM'"""
    d = datetime.strptime(value, helpdesk.FMT)
    return d.strftime("%a %b %d, %I:%M %p").replace(" 0", " ")
