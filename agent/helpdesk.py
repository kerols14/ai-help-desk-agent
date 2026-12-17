"""
Everything the agent reads from or writes to the help desk's SQLite database.

The agent shares one database file with the Help Desk Ticket System, so a ticket the agent
creates shows up in the help desk app straight away, and the help desk's rules still apply:
new tickets start as "New", and only a technician's action starts the SLA "first response" clock.
"""
import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime

FMT = "%Y-%m-%d %H:%M:%S"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT_AUTHOR = "AI Help Desk Agent"


def now_str():
    return datetime.now().strftime(FMT)


def connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def open_db(db_path):
    conn = connect(db_path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def setup(db_path, helpdesk_dir):
    """Makes sure the help desk database exists (built by the help desk project) and adds the agent's tables."""
    if not os.path.exists(db_path):
        if not os.path.isdir(helpdesk_dir):
            raise SystemExit(
                f"Can't find the Help Desk Ticket System at {helpdesk_dir}.\n"
                "Put the help-desk-ticket-system folder next to this one, or set HELPDESK_DIR.")
        # Reuse the help desk's own code to build its tables and sample data.
        sys.path.insert(0, helpdesk_dir)
        try:
            import database as helpdesk_database  # the help desk project's database.py
            helpdesk_database.create_if_missing(db_path, with_sample_data=True)
        finally:
            sys.path.remove(helpdesk_dir)
    with open(os.path.join(HERE, "sql", "agent_schema.sql"), encoding="utf-8") as f, open_db(db_path) as conn:
        conn.executescript(f.read())


# ------------------------------------------------------------------ lookups
def requesters(conn):
    return conn.execute("SELECT * FROM requesters ORDER BY full_name").fetchall()


def requester(conn, requester_id):
    return conn.execute("SELECT * FROM requesters WHERE requester_id = ?", (requester_id,)).fetchone()


def priority_row(conn, name):
    return conn.execute("SELECT * FROM priorities WHERE name = ?", (name,)).fetchone()


def category_id(conn, name):
    row = conn.execute("SELECT category_id FROM categories WHERE name = ?", (name,)).fetchone()
    return row["category_id"] if row else None


# ------------------------------------------------------------------ technician routing
TECH_STATS = """
SELECT te.tech_id, te.full_name, te.tier,
       (SELECT COUNT(*) FROM tickets t WHERE t.tech_id = te.tech_id AND t.status <> 'Resolved') AS open_tickets,
       COUNT(t.ticket_id) AS solved_in_category,
       AVG(CASE WHEN julianday(t.resolved_at) <= julianday(t.created_at) + p.resolve_hours / 24.0
                THEN 1.0 ELSE 0.0 END) AS on_time_rate
FROM technicians te
LEFT JOIN tickets t    ON t.tech_id = te.tech_id AND t.status = 'Resolved' AND t.category_id = :category_id
LEFT JOIN priorities p ON p.priority_id = t.priority_id
WHERE te.active = 1
GROUP BY te.tech_id
"""


def suggest_technician(conn, category, priority, security_incident=False, pending=None):
    """
    Picks who should take a ticket. Critical tickets and security incidents go to tier 2.
    Otherwise: the technician with the lightest open workload, with credit for experience
    in this category and for meeting SLA targets on it. `pending` counts tickets already suggested
    for each technician in this batch, so one person doesn't get the whole queue.
    """
    pending = pending or {}
    stats = conn.execute(TECH_STATS, {"category_id": category_id(conn, category)}).fetchall()
    if not stats:
        return None
    pool = stats
    escalate = priority == "Critical" or security_incident
    if escalate and any(s["tier"] == 2 for s in stats):
        pool = [s for s in stats if s["tier"] == 2]
    else:
        pool = [s for s in stats if s["tier"] == 1] or stats

    def cost(s):
        experience = min(s["solved_in_category"], 25) / 25          # 0..1
        on_time = s["on_time_rate"] if s["on_time_rate"] is not None else 0.5
        return s["open_tickets"] + pending.get(s["tech_id"], 0) - 2.0 * experience - 3.0 * on_time

    best = min(pool, key=cost)
    pending[best["tech_id"]] = pending.get(best["tech_id"], 0) + 1
    on_time = best["on_time_rate"]
    open_count = best["open_tickets"]
    reason = (("Tier 2 escalation. " if escalate else "")
              + f"{open_count} open ticket{'s' if open_count != 1 else ''}, "
              + f"solved {best['solved_in_category']} {category} tickets"
              + (f" ({on_time:.0%} on time)" if on_time is not None else ""))
    return {"tech_id": best["tech_id"], "name": best["full_name"], "tier": best["tier"], "reason": reason}


# ------------------------------------------------------------------ tickets
def create_ticket(conn, requester_id, title, description, category, priority, triage_note, suggestion=None):
    """Creates a ticket exactly like the help desk's own form does, plus a triage note in its history."""
    cat_id = category_id(conn, category)
    pri = priority_row(conn, priority)
    if cat_id is None or pri is None:
        raise ValueError(f"Unknown category or priority: {category} / {priority}")
    now = now_str()
    cur = conn.execute(
        """INSERT INTO tickets (title, description, requester_id, category_id, priority_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (title[:120], description, requester_id, cat_id, pri["priority_id"], now))
    ticket_id = cur.lastrowid
    conn.execute("INSERT INTO ticket_updates (ticket_id, author, note, created_at) VALUES (?, ?, ?, ?)",
                 (ticket_id, "System", "Ticket submitted through the AI help desk chat.", now))
    note = triage_note
    if suggestion:
        note += f" Suggested technician: {suggestion['name']} ({suggestion['reason']})."
    conn.execute("INSERT INTO ticket_updates (ticket_id, author, note, created_at) VALUES (?, ?, ?, ?)",
                 (ticket_id, AGENT_AUTHOR, note, now))
    return ticket_id


TICKET_VIEW = """
SELECT t.ticket_id, t.title, t.status, t.created_at, t.resolved_at, t.resolution, t.requester_id,
       c.name AS category, p.name AS priority, p.response_hours, p.resolve_hours,
       te.full_name AS technician,
       datetime(t.created_at, '+' || p.resolve_hours || ' hours') AS due_at
FROM tickets t
JOIN categories c ON c.category_id = t.category_id
JOIN priorities p ON p.priority_id = t.priority_id
LEFT JOIN technicians te ON te.tech_id = t.tech_id
"""


def ticket_for_requester(conn, ticket_id, requester_id):
    """A ticket, but only if it belongs to this person. Users can't look up other people's tickets."""
    row = conn.execute(TICKET_VIEW + " WHERE t.ticket_id = ? AND t.requester_id = ?",
                       (ticket_id, requester_id)).fetchone()
    if row is None:
        return None
    last = conn.execute("SELECT author, note, created_at FROM ticket_updates WHERE ticket_id = ? "
                        "ORDER BY created_at DESC, update_id DESC LIMIT 1", (ticket_id,)).fetchone()
    return {**dict(row), "last_update": dict(last) if last else None}


def open_tickets_for_requester(conn, requester_id, limit=5):
    rows = conn.execute(TICKET_VIEW + " WHERE t.requester_id = ? AND t.status <> 'Resolved' "
                        "ORDER BY t.created_at DESC LIMIT ?", (requester_id, limit)).fetchall()
    return [dict(r) for r in rows]


def add_note(conn, ticket_id, requester_id, note):
    t = conn.execute("SELECT requester_id FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()
    if t is None or t["requester_id"] != requester_id:
        return False
    who = requester(conn, requester_id)["full_name"]
    conn.execute("INSERT INTO ticket_updates (ticket_id, author, note, created_at) VALUES (?, ?, ?, ?)",
                 (ticket_id, f"{who} (via chat)", note, now_str()))
    return True


# ------------------------------------------------------------------ conversations
def new_conversation(conn, requester_id, mode):
    now = now_str()
    cur = conn.execute("INSERT INTO agent_conversations (requester_id, mode, started_at, updated_at) "
                       "VALUES (?, ?, ?, ?)", (requester_id, mode, now, now))
    return cur.lastrowid


def conversation(conn, conversation_id):
    return conn.execute("SELECT * FROM agent_conversations WHERE conversation_id = ?",
                        (conversation_id,)).fetchone()


def update_conversation(conn, conversation_id, **fields):
    fields["updated_at"] = now_str()
    cols = ", ".join(f"{k} = ?" for k in fields)       # keys come from our own code, never from users
    conn.execute(f"UPDATE agent_conversations SET {cols} WHERE conversation_id = ?",
                 (*fields.values(), conversation_id))


def add_message(conn, conversation_id, role, content, meta=None):
    conn.execute("INSERT INTO agent_messages (conversation_id, role, content, meta, created_at) VALUES (?, ?, ?, ?, ?)",
                 (conversation_id, role, content, json.dumps(meta) if meta else None, now_str()))


def messages(conn, conversation_id):
    rows = conn.execute("SELECT * FROM agent_messages WHERE conversation_id = ? ORDER BY message_id",
                        (conversation_id,)).fetchall()
    return [{**dict(r), "meta": json.loads(r["meta"]) if r["meta"] else None} for r in rows]


# ------------------------------------------------------------------ triage queue
UNASSIGNED_TICKETS = """
SELECT t.ticket_id, t.title, t.description, t.created_at, r.full_name AS requester, r.department,
       c.name AS category, p.name AS priority
FROM tickets t
JOIN requesters r ON r.requester_id = t.requester_id
JOIN categories c ON c.category_id = t.category_id
JOIN priorities p ON p.priority_id = t.priority_id
WHERE t.status = 'New' AND t.tech_id IS NULL
ORDER BY t.created_at
"""
