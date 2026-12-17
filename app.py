"""
AI Help Desk Agent: a chat assistant on top of the Help Desk Ticket System.

    python app.py          then open http://127.0.0.1:5001

Runs in one of two modes:
  * claude  - Claude (via the Anthropic API) decides what to do and writes the replies.
  * offline - a rules-based agent with the same tools. No API key or internet needed.
By default it uses Claude when ANTHROPIC_API_KEY is set, and offline mode otherwise.
"""
import html
import logging
import os

import markdown as md
from flask import Flask, abort, jsonify, redirect, render_template, request, url_for
from markupsafe import Markup

from agent import helpdesk
from agent.knowledge_base import KnowledgeBase
from agent.offline_agent import OfflineAgent
from agent.triage import PRIORITIES, triage

HERE = os.path.dirname(os.path.abspath(__file__))
log = logging.getLogger("agent")

SUGGESTIONS = [
    "I'm locked out of my account",
    "The front desk printer is jammed",
    "My laptop is really slow",
    "I clicked a link in a weird email and typed my password",
    "The internet is down at the whole front desk",
    "We have a new hire starting Monday",
]


def choose_mode(requested):
    requested = (requested or "auto").lower()
    if requested == "auto":
        return "claude" if os.environ.get("ANTHROPIC_API_KEY") else "offline"
    if requested not in ("claude", "offline"):
        raise SystemExit("AGENT_MODE must be auto, claude or offline")
    return requested


def render_markdown(text):
    """Agent text -> safe HTML. HTML in the text is escaped first, so a message can't inject scripts."""
    return Markup(md.markdown(html.escape(text, quote=False), extensions=["sane_lists"]))


def create_app(db_path=None, mode=None, claude_client=None):
    app = Flask(__name__)
    helpdesk_dir = os.path.abspath(os.environ.get("HELPDESK_DIR", os.path.join(HERE, "..", "help-desk-ticket-system")))
    db_path = db_path or os.environ.get("HELPDESK_DB", os.path.join(helpdesk_dir, "helpdesk.db"))
    helpdesk.setup(db_path, helpdesk_dir)

    kb = KnowledgeBase(os.path.join(HERE, "knowledge-base"))
    offline = OfflineAgent(kb)
    mode = choose_mode(mode or os.environ.get("AGENT_MODE"))
    claude = None
    if mode == "claude":
        from agent.claude_agent import ClaudeAgent
        claude = ClaudeAgent(kb, client=claude_client)
    app.config.update(MODE=mode, DB_PATH=db_path,
                      HELPDESK_URL=os.environ.get("HELPDESK_URL", "http://127.0.0.1:5000").rstrip("/"))

    def db():
        return helpdesk.open_db(db_path)

    @app.context_processor
    def globals_for_templates():
        return {"mode": app.config["MODE"], "helpdesk_url": app.config["HELPDESK_URL"]}

    app.add_template_filter(render_markdown, "markdown")

    @app.template_filter("short")
    def short_time(value):
        if not value:
            return ""
        from datetime import datetime
        return datetime.strptime(value, helpdesk.FMT).strftime("%b %d, %I:%M %p").replace(" 0", " ")

    @app.template_filter("time_only")
    def time_only(value):
        """Today -> '8:24 PM'; earlier -> 'Dec 14, 8:24 PM'."""
        from datetime import datetime
        d = datetime.strptime(value, helpdesk.FMT)
        fmt = "%I:%M %p" if d.date() == datetime.now().date() else "%b %d, %I:%M %p"
        return d.strftime(fmt).lstrip("0").replace(" 0", " ")

    # ---------------------------------------------------------------- chat
    @app.route("/")
    def chat():
        with db() as conn:
            people = helpdesk.requesters(conn)
        return render_template("chat.html", requesters=people, suggestions=SUGGESTIONS,
                               article_count=len(kb.articles))

    @app.post("/api/chat")
    def api_chat():
        data = request.get_json(silent=True) or {}
        message = str(data.get("message", "")).strip()
        if not message:
            return jsonify(error="Type a message first."), 400
        if len(message) > 2000:
            return jsonify(error="That message is too long. Keep it under 2,000 characters."), 400
        try:
            requester_id = int(data.get("requester_id"))
        except (TypeError, ValueError):
            return jsonify(error="Choose who you are first."), 400

        with db() as conn:
            if helpdesk.requester(conn, requester_id) is None:
                return jsonify(error="Unknown employee."), 400
            conv = None
            if data.get("conversation_id"):
                conv = helpdesk.conversation(conn, int(data["conversation_id"]))
                # A chat belongs to one person, and a solved chat is finished: start a fresh one.
                if conv is None or conv["requester_id"] != requester_id or conv["outcome"] == "self_solved":
                    conv = None
            if conv is None:
                conv = helpdesk.conversation(conn, helpdesk.new_conversation(conn, requester_id, mode))

            helpdesk.add_message(conn, conv["conversation_id"], "user", message)
            reply = None
            if claude is not None:
                from agent.claude_agent import ClaudeUnavailable
                conn.execute("SAVEPOINT claude_turn")
                try:
                    reply = claude.respond(conn, conv, message)
                    conn.execute("RELEASE claude_turn")
                except ClaudeUnavailable as e:
                    # Undo anything Claude's tools did this turn, so the offline agent starts clean.
                    conn.execute("ROLLBACK TO claude_turn")
                    conn.execute("RELEASE claude_turn")
                    log.warning("Claude unavailable (%s); answering with the offline agent", e)
            if reply is None:
                reply = offline.respond(conn, helpdesk.conversation(conn, conv["conversation_id"]), message)
                reply.fell_back = claude is not None
            helpdesk.add_message(conn, conv["conversation_id"], "agent", reply.text,
                                 {"insight": reply.insight, "trace": reply.trace, "quick_replies": reply.quick_replies})
            conv = helpdesk.conversation(conn, conv["conversation_id"])

        body = reply.to_dict()
        body.update(conversation_id=conv["conversation_id"], html=str(render_markdown(reply.text)),
                    outcome=conv["outcome"], ticket_id=conv["ticket_id"])
        return jsonify(body)

    # ---------------------------------------------------------------- knowledge base
    @app.route("/kb")
    def kb_index():
        q = request.args.get("q", "").strip()
        results = kb.search(q, limit=8) if q else []
        groups = {}
        for a in kb.articles:
            groups.setdefault(a.category, []).append(a)
        return render_template("kb_index.html", groups=groups, q=q, results=results)

    @app.route("/kb/<slug>")
    def kb_article(slug):
        article = kb.by_slug.get(slug)
        if article is None:
            abort(404)
        # Articles are our own trusted files, so their Markdown is rendered as written.
        body = Markup(md.markdown(article.body, extensions=["sane_lists"]))
        return render_template("kb_article.html", article=article, body=body)

    # ---------------------------------------------------------------- console
    @app.route("/console")
    def console():
        with db() as conn, open(os.path.join(HERE, "sql", "console.sql"), encoding="utf-8") as f:
            queries = {name: sql for name, sql in _split_queries(f.read())}
            data = {name: conn.execute(sql).fetchall() for name, sql in queries.items()}
        totals = data["totals"][0]
        return render_template("console.html", t=totals, by_category=data["by_category"],
                               articles=data["article_effectiveness"], recent=data["recent"],
                               gaps=data["knowledge_gaps"], priorities=data["priority_mix"], kb=kb.by_slug)

    @app.route("/console/<int:conversation_id>")
    def conversation_detail(conversation_id):
        with db() as conn:
            conv = helpdesk.conversation(conn, conversation_id)
            if conv is None:
                abort(404)
            who = helpdesk.requester(conn, conv["requester_id"])
            msgs = helpdesk.messages(conn, conversation_id)
        return render_template("conversation.html", c=conv, who=who, messages=msgs)

    # ---------------------------------------------------------------- triage queue
    @app.route("/triage")
    def triage_queue():
        with db() as conn:
            rows = conn.execute(helpdesk.UNASSIGNED_TICKETS).fetchall()
            items = []
            for row in rows:
                # Triage what the user wrote, not the list of articles they already tried.
                text = f"{row['title']}. " + row["description"].split("\n\nSelf-help already tried:")[0]
                items.append({"ticket": row, "triage": triage(text, kb.search(text))})
            # Most urgent first, and urgent tickets get first pick of technicians.
            items.sort(key=lambda i: (PRIORITIES.index(i["triage"].priority), i["ticket"]["created_at"]))
            pending = {}
            for i in items:
                t = i["triage"]
                i["tech"] = helpdesk.suggest_technician(conn, t.category, t.priority, t.security_incident, pending)
            technicians = conn.execute("SELECT * FROM technicians WHERE active = 1 ORDER BY full_name").fetchall()
        return render_template("triage.html", items=items, technicians=technicians)

    @app.post("/triage/<int:ticket_id>/approve")
    def approve_triage(ticket_id):
        """A technician accepts the agent's suggestion: assign, set priority, start work (help desk rules)."""
        form = request.form
        with db() as conn:
            t = conn.execute("SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()
            if t is None:
                abort(404)
            if t["status"] != "New" or t["tech_id"] is not None:
                return redirect(url_for("triage_queue"))
            tech = conn.execute("SELECT * FROM technicians WHERE tech_id = ? AND active = 1",
                                (form.get("tech_id", type=int),)).fetchone()
            pri = helpdesk.priority_row(conn, form.get("priority", ""))
            if tech is None or pri is None:
                abort(400)
            now = helpdesk.now_str()
            conn.execute("""UPDATE tickets SET tech_id = ?, priority_id = ?, status = 'In progress',
                            first_response_at = COALESCE(first_response_at, ?) WHERE ticket_id = ?""",
                         (tech["tech_id"], pri["priority_id"], now, ticket_id))
            note = f"Assigned to {tech['full_name']}. Status changed to In progress."
            if pri["priority_id"] != t["priority_id"]:
                note += f" Priority changed to {pri['name']}."
            conn.execute("INSERT INTO ticket_updates (ticket_id, author, note, created_at) VALUES (?, ?, ?, ?)",
                         (ticket_id, tech["full_name"], note + " (Triage suggested by the AI Help Desk Agent.)", now))
        return redirect(url_for("triage_queue", done=ticket_id))

    @app.route("/api/health")
    def health():
        return jsonify(status="ok", mode=app.config["MODE"], articles=len(kb.articles))

    return app


def _split_queries(text):
    import re
    parts = re.split(r"^-- name: (\w+)\s*$", text, flags=re.M)
    return [(parts[i], parts[i + 1].strip()) for i in range(1, len(parts), 2)]


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    application = create_app()
    print(f"AI Help Desk Agent running in {application.config['MODE']} mode: http://127.0.0.1:5001")
    application.run(port=5001, debug=os.environ.get("FLASK_DEBUG") == "1")
