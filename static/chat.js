// Chat page: sends messages to /api/chat and draws the reply plus the "Behind the scenes" panel.
(() => {
  const $ = (id) => document.getElementById(id);
  const messages = $("messages"), input = $("input"), send = $("send"), quick = $("quick");
  const insightBox = $("insight"), requester = $("requester"), form = $("composer");
  const BOT = document.querySelector(".chat-head .avatar").innerHTML;
  let conversationId = null, busy = false;
  const panel = {};   // the latest insight, merged across turns

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const STEP_LABELS = {
    search_knowledge_base: "Searched the help articles", triage: "Triaged the problem",
    create_ticket: "Opened a ticket", get_ticket_status: "Looked up the ticket",
    list_my_open_tickets: "Checked your open tickets", add_note_to_ticket: "Added your note to the ticket",
    mark_solved: "Closed the chat as solved",
  };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const initials = () => requester.selectedOptions[0].text.replace("Dr. ", "").split(" ")
    .slice(0, 2).map((w) => w[0]).join("");

  function addMessage(role, html) {
    $("welcome")?.remove();
    const row = document.createElement("div");
    row.className = `msg ${role}`;
    const avatar = role === "agent" ? `<span class="avatar sm">${BOT}</span>`
                                    : `<span class="avatar sm user">${esc(initials())}</span>`;
    row.innerHTML = `${avatar}<div class="bubble">${html}</div>`;
    messages.appendChild(row);
    messages.scrollTop = messages.scrollHeight;
    return row;
  }

  function setQuick(options) {
    quick.innerHTML = "";
    options.forEach((text, i) => {
      const b = document.createElement("button");
      b.className = "chip" + (i === 0 ? " primary" : "");
      b.textContent = text;
      b.onclick = () => text === "Start a new request" ? reset() : say(text);
      quick.appendChild(b);
    });
  }

  function reset() {
    conversationId = null;
    Object.keys(panel).forEach((k) => delete panel[k]);
    messages.innerHTML = "";
    setQuick([]);
    insightBox.innerHTML = `<div class="empty">New request. Describe the problem and I'll take it from here.</div>`;
    addMessage("agent", "<p>Sure, what's the new problem?</p>");
    input.focus();
  }

  async function say(text) {
    text = text.trim();
    if (!text || busy) return;
    busy = true; send.disabled = true; setQuick([]);
    addMessage("user", esc(text));
    input.value = ""; autosize();
    const typing = addMessage("agent", "<i></i><i></i><i></i>");
    typing.classList.add("typing");
    try {
      const [res] = await Promise.all([
        fetch("/api/chat", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: text, requester_id: requester.value, conversation_id: conversationId }),
        }),
        new Promise((r) => setTimeout(r, 450)),   // a short pause reads more naturally than an instant reply
      ]);
      const data = await res.json();
      if (!res.ok) { typing.remove(); addMessage("agent", `<p>${esc(data.error || "Something went wrong.")}</p>`); return; }
      await playSteps(typing, data.trace || []);
      if (conversationId && data.conversation_id !== conversationId) {
        Object.keys(panel).forEach((k) => delete panel[k]);   // the server started a fresh chat
      }
      conversationId = data.conversation_id;
      const note = data.fell_back ? `<span class="fellback">Claude was unavailable, so the offline agent answered.</span>` : "";
      const ticket = (data.trace || []).some((s) => s.tool === "create_ticket") ? data.insight.ticket : null;
      addMessage("agent", data.html + note + (ticket ? ticketCard(ticket) : ""));
      setQuick(data.quick_replies || []);
      messages.scrollTop = messages.scrollHeight;      // the quick replies take space; keep the newest message in view
      Object.assign(panel, data.insight);
      panel.trace = [...(panel.trace || []), ...data.trace];
      renderInsight();
    } catch (err) {
      typing.remove();
      addMessage("agent", "<p>I couldn't reach the server. Is the app still running?</p>");
    } finally {
      busy = false; send.disabled = !input.value.trim(); input.focus();
    }
  }

  // ---------------------------------------------------------------- agent steps, shown as they "happen"
  // The server has already done the work; replaying its tool calls one by one shows the user what
  // the agent did on their behalf, then folds into a one-line summary they can open again.
  function stepDetail(step) {
    if (step.tool !== "search_knowledge_base") return step.result;
    const best = step.result.split(", ")[0].replace(/\s*\([\d.]+\)$/, "");
    return best && !/^no /i.test(best) ? "Best match: " + best : step.result;
  }

  async function playSteps(typing, trace) {
    if (!trace.length) { typing.remove(); return; }
    typing.classList.remove("typing");
    typing.classList.add("steps-row");
    const bubble = typing.querySelector(".bubble");
    bubble.className = "bubble steps";
    bubble.innerHTML = `<ol></ol>`;
    const list = bubble.querySelector("ol");
    for (const step of trace) {
      const li = document.createElement("li");
      li.className = "running";
      li.innerHTML = `<span class="dot"></span><span><b>${esc(STEP_LABELS[step.tool] || step.tool)}</b>
        <small>${esc(stepDetail(step))}</small></span>`;
      list.appendChild(li);
      messages.scrollTop = messages.scrollHeight;
      await sleep(reducedMotion ? 0 : 420);
      li.className = "done";
    }
    await sleep(reducedMotion ? 0 : 250);
    const n = trace.length;
    bubble.outerHTML = `<details class="bubble steps folded"><summary>${n} step${n === 1 ? "" : "s"} done:
      ${esc(trace.map((s) => (STEP_LABELS[s.tool] || s.tool).split(" ")[0].toLowerCase()).join(", "))}</summary>
      ${list.outerHTML}</details>`;
  }

  function at(hours) {
    const d = new Date(Date.now() + hours * 3600e3);
    const sameDay = d.toDateString() === new Date().toDateString();
    const time = d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
    return sameDay ? `today ${time}` : `${d.toLocaleDateString("en-US", { weekday: "short" })} ${time}`;
  }

  function ticketCard(t) {
    const tech = t.suggested_technician;
    const techInitials = tech ? tech.name.split(" ").map((w) => w[0]).join("").slice(0, 2) : "?";
    return `<div class="tcard ${esc(t.priority)}">
      <div class="tcard-head"><span>Ticket <b>#${esc(t.ticket_id)}</b> created</span><span class="badge ${esc(t.priority)}">${esc(t.priority)}</span></div>
      <div class="tcard-body">
        <div><small>First response by</small><b>${at(t.response_hours)}</b></div>
        <div><small>Target fix by</small><b>${at(t.resolve_hours)}</b></div>
        ${tech ? `<div class="tech"><span class="avatar sm tech-av">${esc(techInitials)}</span>
          <span><small>Assigned to</small><b>${esc(tech.name)}</b></span></div>` : ""}
      </div></div>`;
  }

  // ---------------------------------------------------------------- side panel
  function meterClass(v) { return v >= 0.7 ? "ok" : v >= 0.4 ? "mid" : "low"; }

  function renderInsight() {
    let html = "";
    const t = panel.ticket;
    if (t) {
      const tech = t.suggested_technician;
      html += `<section><h3>Ticket</h3><div class="ticket-card">
        <div class="num">#${esc(t.ticket_id)} <span class="badge ${esc(t.priority)}">${esc(t.priority)}</span></div>
        <div class="muted small">${esc(t.title)}</div>
        <dl class="kv">
          <dt>Category</dt><dd>${esc(t.category)}</dd>
          <dt>Respond in</dt><dd>${esc(t.response_hours)} h</dd>
          <dt>Fix within</dt><dd>${esc(t.resolve_hours)} h</dd>
          ${tech ? `<dt>Routed to</dt><dd>${esc(tech.name)} <span class="muted">· tier ${esc(tech.tier)}</span></dd>` : ""}
        </dl>
        ${tech ? `<div class="muted small" style="margin-bottom:10px">${esc(tech.reason)}</div>` : ""}
        <a class="button ghost" style="width:100%" href="${esc(document.body.dataset.helpdesk)}/tickets/${esc(t.ticket_id)}" target="_blank" rel="noopener">Open in help desk ↗</a>
      </div></section>`;
    } else if (panel.solved) {
      html += `<section><h3>Outcome</h3><span class="badge self_solved">Solved by self-help, no ticket needed</span></section>`;
    }
    const tr = panel.triage;
    if (tr) {
      html += `<section><h3>Triage</h3><dl class="kv">
        <dt>Category</dt><dd>${esc(tr.category)}</dd>
        <dt>Priority</dt><dd><span class="badge ${esc(tr.priority)}">${esc(tr.priority)}</span>
          ${tr.security_incident ? `<span class="badge security">Security</span>` : ""}</dd>
        <dt>Impact</dt><dd>${esc(tr.impact)}</dd>
        <dt>Urgency</dt><dd>${esc(tr.urgency)}</dd>
        <dt>Confidence</dt><dd>${Math.round(tr.confidence * 100)}%
          <div class="meter ${meterClass(tr.confidence)}"><span style="width:${Math.round(tr.confidence * 100)}%"></span></div></dd>
      </dl><ul class="reasons">${tr.reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul></section>`;
    }
    if (panel.articles?.length) {
      html += `<section><h3>Knowledge base matches</h3>` + panel.articles.map((a) => `
        <a class="article ${a.good_match ? "good" : ""}" href="/kb/${esc(a.slug)}" target="_blank">
          <div class="row"><strong>${esc(a.title)}</strong><span class="score">${esc(a.score)}</span></div>
          <small>${esc(a.section)}${a.good_match ? " · good match" : ""}</small></a>`).join("") + `</section>`;
    }
    if (panel.trace?.length) {
      html += `<section><h3>Agent steps</h3><ol class="trace">` + panel.trace.map((s) => `
        <li><code>${esc(s.tool)}</code><span class="res">→ ${esc(s.result)}</span></li>`).join("") + `</ol></section>`;
    }
    insightBox.innerHTML = html || `<div class="empty">Waiting for details…</div>`;
  }

  // ---------------------------------------------------------------- input
  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 160) + "px";
  }
  input.addEventListener("input", () => { autosize(); send.disabled = busy || !input.value.trim(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); say(input.value); }
  });
  form.addEventListener("submit", (e) => { e.preventDefault(); say(input.value); });
  document.querySelectorAll("[data-say]").forEach((b) => b.addEventListener("click", () => say(b.dataset.say)));
  requester.addEventListener("change", () => { if (conversationId) reset(); });
  input.focus();
})();
