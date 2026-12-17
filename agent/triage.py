"""
Ticket triage without an AI model: which category is it, and how urgent is it?

Category: every category has a list of words and phrases with weights. The message gets a
score for each category, and the knowledge base search gets a small vote too.

Priority: the ITIL method most help desks use. Two questions:
  * Impact:  how many people are affected?   (one person / a team or shared device / the office)
  * Urgency: how badly is work blocked?      (a request / slowed down / stopped)
A fixed table (the "priority matrix") turns the two answers into Critical, High, Medium or Low.
Security incidents (a clicked phishing link, ransomware) are always raised, whatever the table says.

Every decision keeps its reasons, so a technician can see *why* the agent chose it.
"""
import math
import re
from dataclasses import asdict, dataclass, field

CATEGORIES = ["Password and login", "Printer", "Hardware", "Software",
              "Network and Wi-Fi", "Email", "New user and access"]
PRIORITIES = ["Critical", "High", "Medium", "Low"]

# term -> weight. A term ending in "*" matches any word that starts with it.
LEXICON = {
    "Password and login": {
        "password": 3, "passwords": 3, "locked out": 4, "locked": 2, "lockout": 4, "unlock": 3,
        "log in": 2, "login": 2, "log on": 2, "sign in": 2, "signin": 2, "sign-in": 2, "can't sign": 3,
        "expired": 2, "forgot": 2, "reset my password": 3, "invalid password": 3, "account disabled": 3,
        "account got disabled": 3, "account has been locked": 4, "mfa": 4, "two-factor": 4, "2fa": 4,
        "authenticator": 4, "multi-factor": 4, "verification code": 3, "new phone": 3, "lost my phone": 3,
        "credentials": 2,
    },
    "Printer": {
        "print*": 4, "printer": 4, "paper jam": 5, "jam*": 3, "toner": 4, "cartridge": 3, "tray": 2,
        "scanner": 2, "blank pages": 3, "print queue": 4,
    },
    "Hardware": {
        "laptop": 1, "computer": 1, "pc": 1, "slow": 2, "freez*": 2, "won't turn on": 4, "wont turn on": 4,
        "dead": 2, "monitor": 4, "no signal": 4, "screen": 2, "flicker*": 3, "keyboard": 4, "mouse": 4,
        "dock": 4, "docking": 4, "charging": 2, "battery": 3, "headset": 4, "microphone": 3, "webcam": 3,
        "takes 10 minutes to start": 3, "start up": 2, "startup": 2, "power": 2, "hard drive": 3,
        "clicking noise": 3, "barcode": 5, "blue screen": 5, "restarts": 2, "cable": 2, "usb": 2, "spilled": 4, "shut off": 3, "x-ray computer": 3, "operatory": 1,
    },
    "Software": {
        "software": 3, "program": 2, "install*": 3, "crash*": 3, "keeps closing": 3, "won't open": 2,
        "adobe": 4, "acrobat": 4, "excel": 5, "word": 3, "zoom": 3, "visio": 4, "teams": 4, "chrome": 3, "browser": 3, "certificate": 3, "portal": 1, "notepad": 3, "license": 3,
        "update*": 2, "windows update": 4, "working on updates": 4, "error code": 2, "error": 1,
        "imaging software": 4, "charting software": 4, "patient records program": 3, "application": 2,
        "app": 1,
    },
    "Network and Wi-Fi": {
        "wifi": 5, "wi-fi": 5, "wireless": 4, "internet": 4, "get on the network": 5, "network": 3, "online": 2, "ethernet": 5,
        "vpn": 5, "s drive": 4, "shared drive": 4, "mapped drive": 4, "network path": 5,
        "websites": 3, "connect*": 2, "dropping": 3, "disconnect*": 3, "globalprotect": 5,
    },
    "Email": {
        "email*": 3, "e-mail": 3, "outlook": 3, "mailbox": 5, "inbox": 3, "phishing": 6, "suspicious": 3, "gift card*": 4, "emailed": 3,
        "junk": 4, "spam": 4, "quarantine": 4, "out of office": 5, "attachment": 2, "sender": 3,
        "clicked a link": 4, "weird email": 4, "ransom": 3, "syncing": 2, "working offline": 3,
    },
    "New user and access": {
        "new hire": 6, "new employee": 6, "starting monday": 5, "starts next week": 5, "onboard*": 5,
        "set up their account": 5, "needs an email": 4, "access to": 4, "need access": 5,
        "permission": 4, "added to the": 3, "group": 2, "last day": 5, "terminated": 6, "leaving": 3,
        "disable his": 4, "disable her": 4, "disable their": 4, "accounts disabled": 5, "offboard*": 5,
        "folder": 2, "rights to": 4, "admin rights": 6, "starts on": 5, "needs a login": 5, "still has access": 6, "let go": 4, "edit rights": 5, "distribution list": 5, "quit": 3, "remove her access": 5, "remove his access": 5, "remove their access": 5, "hiring": 4, "new hygienist": 5, "new dental assistant": 5,
    },
}

# ----------------------------------------------------------------- priority signals
# Each signal is (regex, reason shown to the technician).
IMPACT_HIGH = [
    (r"\b(whole|entire) (office|clinic|practice|front desk|team|building|floor)\b", "affects a whole area"),
    (r"\b(everyone|everybody|nobody|no one|all (the )?(computers|pcs|staff|users|printers))\b", "affects many people"),
    (r"\bnone of the\b|\ball of (the )?(operator|room|printer|computer)", "affects every device of its kind"),
    (r"\boperatories\b|\boperatory \d+ and \d+\b|\bx-ray system\b", "clinical systems are affected"),
    (r"\bnetwork is down\b|\binternet is down\b", "network outage"),
    (r"\bevery (computer|pc|workstation|printer|phone|room|operatory)\b|\b(in|for) the (whole |entire )?building\b", "affects every device"),
    (r"\bpatient in the chair\b|\bfor the patient\b|\bpatient care\b", "patient care is stopped"),
    (r"\b(operatory|x-ray computer|x-ray pc)\b.*\b(won't|wont|dead|down|not)\b", "clinical computer is down"),
]
IMPACT_MEDIUM = [
    (r"\b(front desk|back office|break room|billing office|lab|waiting room|hallway|reception)\b", "shared area or team device"),
    (r"\bwe\b|\bour\b", "affects a team"),
]
URGENCY_HIGH = [
    (r"\b(can't|cannot|cant|unable to) (work|do anything|do my job|check (patients )?in|see (the )?(x-rays?|patients?|images?))\b", "work is stopped"),
    (r"\bstuck (at|on) the (login|sign-in|sign in) screen\b|\bshut off\b|\bspilled\b|\blost network\b", "user is stopped"),
    (r"\bpatients? (are )?waiting\b|\b(line|full) of patients\b|\bpatient in the chair\b|\bcan't check patients in\b|\bhave to schedule patients\b", "patients are waiting"),
    (r"\bis down\b|\bare down\b|\bwon't turn on\b|\bwont turn on\b|\bis dead\b|\bnot turning on\b", "it is completely down"),
    (r"\blocked out\b|\baccount (has been |got |is )?(locked|disabled)\b", "user is locked out"),
    (r"\blast day\b|\bterminated\b|\bfired\b|\bquit\b|\bremove (his|her|their) access\b", "access must be removed on time"),
    (r"\b(lost|stolen) (my )?(phone|laptop)\b", "lost or stolen device"),
    (r"\b(imaging|charting|x-ray|patient records|practice management) (software|program|system)\b.*\b(crash|clos|won't open)", "clinical software is failing"),
    (r"\b(can't|cannot|can not) (log|sign|get) ?(in|into|on)(to)? (anything|any)\b|\bat all\b.*\b(schedule|patients|work)\b|\b(can't|cannot) get on the (network|internet|wifi)\b",
     "user is completely blocked"),
    (r"\bblue screen\b|\b(restarts|reboots|restarting|rebooting) (over and over|again and again|in a loop|constantly)\b|\bkeeps (restarting|rebooting)\b",
     "the computer keeps crashing"),
    (r"\b(full|busy|packed) (schedule|day) of patients\b|\bfull schedule\b", "a full schedule is waiting"),
    (r"\bstill (has|have) access\b|\blet (an? |the )?[a-z ]{0,30}go\b", "a former employee still has access"),
    (r"\b(lost|no) (internet|network|connection)\b", "connection is lost"),
    (r"\bcan't finish\b|\bcan't (sign|log) ?in\b|\bcannot (sign|log) ?in\b", "user can't sign in or finish work"),
]
URGENCY_LOW = [
    (r"\b(install|add|get|set up) .*\b(on|to) my\b|\bplease install\b|\bcan i get\b|\b(need|like|want) .* installed\b", "a request, nothing is broken"),
    (r"\bi need a new (mouse ?pad|wrist rest|chair|keyboard|mouse|headset|stapler)\b|\bwrist rest\b|\bmouse ?pad\b", "an equipment request, nothing is broken"),
    (r"\bwhen you get a chance\b|\bno rush\b|\bwhenever you can\b", "user says it isn't urgent"),
    (r"\bhow do i\b|\bhow can i\b", "a how-to question"),
    (r"\b(access|permission|rights) to\b|\bbe added to\b", "an access request"),
    (r"\btoner (is )?low\b|\blow (on )?toner\b|\bsays toner low\b", "a warning, still working"),
    (r"\b(a few|some) keys\b|\bcrackly\b", "a small annoyance"),
]
# Security incidents: someone may have given away a password or run malware.
SECURITY_COMPROMISE = [
    (r"\bclicked (on )?(a|the) link\b", "clicked a link in a suspicious email"),
    (r"\b(typed|entered|gave) (in )?my (password|login|credentials)\b", "may have given away a password"),
    (r"\bopened (an|the) attachment\b", "opened a suspicious attachment"),
    (r"\bransom\b|\bencrypted\b|\bhacked\b|\bvirus\b|\bmalware\b", "signs of malware"),
]
SECURITY_SUSPECT = [
    (r"\b(will be|is being|gets) (deleted|closed|suspended|locked)\b.*\b(unless|click|link)\b|\bverify your (account|mailbox|password)\b",
     "a scare-tactic email, a classic phishing sign"),
    (r"\bphishing\b|\bsuspicious email\b|\bweird email\b|\bscam\b|\bconfirm my password\b|\bfake (email|page|website|site)\b|\bgift cards?\b",
     "possible phishing"),
]
COMPROMISE_SIGNS = r"\bspam from me\b|\bsending (emails|spam)\b|\bransom\b|\bencrypted\b|\bnow (my|the|there)\b|\bfiles (look|are) (strange|weird|renamed)\b|\bpop-?ups?\b"

# The ITIL priority matrix: MATRIX[impact][urgency]
MATRIX = {
    "high":   {"high": "Critical", "medium": "High",   "low": "Medium"},
    "medium": {"high": "High",     "medium": "Medium", "low": "Low"},
    "low":    {"high": "High",     "medium": "Medium", "low": "Low"},
}

# Requests that need a person (approval, licenses, hardware), so self-help can't solve them.
SERVICE_REQUEST = [
    r"\bnew hire\b", r"\bnew employee\b", r"\bstart(s|ing) (on )?(monday|next week|tomorrow)\b", r"\blast day\b",
    r"\bterminated\b", r"\b(need|request|get|want) access\b", r"\baccess to the\b", r"\bpermission to\b",
    r"\bbe added to\b", r"\binstall(ed)?\b.*\b(on|for) my\b|\bplease install\b|\bneed .* installed\b",
    r"\bcan i get (microsoft |adobe )?[a-z]+\b",
]


@dataclass
class Triage:
    category: str
    priority: str
    confidence: float                    # 0..1, how sure the category guess is
    impact: str
    urgency: str
    security_incident: bool
    service_request: bool
    reasons: list = field(default_factory=list)
    scores: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


def _match_term(term, text):
    if term.endswith("*"):
        return re.search(r"\b" + re.escape(term[:-1]) + r"[a-z\-]*", text) is not None
    return re.search(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", text) is not None


def _first(patterns, text):
    for pattern, reason in patterns:
        if re.search(pattern, text):
            return reason
    return None


def normalize(text):
    text = text.lower().replace("’", "'")
    return re.sub(r"\s+", " ", text)


def classify_category(text, kb_results=()):
    """Scores every category; returns (best, confidence, scores, matched terms of the best)."""
    scores, hits = {}, {}
    for cat, terms in LEXICON.items():
        matched = [t.rstrip("*") for t in terms if _match_term(t, text)]
        scores[cat] = float(sum(terms[t] for t in terms if t.rstrip("*") in matched))
        hits[cat] = matched
    # The best knowledge base article gets a vote for its category.
    if kb_results:
        top = kb_results[0]
        scores[top.article.category] += min(top.score / 3.0, 3.0)
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    (best, top), (_, second) = ranked[0], ranked[1]
    if top == 0:
        return "Hardware", 0.15, scores, []          # nothing matched: a safe default for a human to fix
    strength = 1 - math.exp(-top / 4)                 # more evidence -> closer to 1
    margin = (top - second) / top                     # a clear winner -> closer to 1
    confidence = round(min(0.99, 0.55 * strength + 0.45 * margin), 2)
    return best, confidence, {k: round(v, 1) for k, v in scores.items()}, hits[best]


def triage(message, kb_results=()):
    text = normalize(message)
    category, confidence, scores, terms = classify_category(text, kb_results)
    reasons = []
    # Show each matched word once: "printer" already covers "print".
    terms = [t for t in terms if not any(o != t and o.startswith(t) for o in terms)]
    if terms:
        reasons.append(f"{category}: matched " + ", ".join(f"“{t}”" for t in terms[:4]))
    elif confidence < 0.3:
        reasons.append("No clear category. A technician should check it.")

    impact_reason = _first(IMPACT_HIGH, text)
    impact = "high" if impact_reason else None
    if not impact:
        impact_reason = _first(IMPACT_MEDIUM, text)
        impact = "medium" if impact_reason else "low"
    reasons.append(f"Impact {impact}: " + (impact_reason or "one person"))

    urgency_reason = _first(URGENCY_HIGH, text)
    urgency = "high" if urgency_reason else None
    if not urgency:
        urgency_reason = _first(URGENCY_LOW, text)
        urgency = "low" if urgency_reason else "medium"
    reasons.append(f"Urgency {urgency}: " + (urgency_reason or "work is slowed down"))

    priority = MATRIX[impact][urgency]

    security = False
    compromise = _first(SECURITY_COMPROMISE, text)
    suspect = _first(SECURITY_SUSPECT, text)
    if compromise:
        security = True
        priority = "Critical" if re.search(COMPROMISE_SIGNS, text) else _raise_to(priority, "High")
        reasons.append(f"Security incident: {compromise}")
    elif suspect:
        security = True
        priority = _raise_to(priority, "High")
        reasons.append(f"Security: {suspect}, reviewed quickly")

    service = any(re.search(p, text) for p in SERVICE_REQUEST)
    if service:
        reasons.append("Service request: needs a technician or approval, not self-help")

    return Triage(category=category, priority=priority, confidence=confidence, impact=impact,
                  urgency=urgency, security_incident=security, service_request=service,
                  reasons=reasons, scores=scores)


def _raise_to(priority, floor):
    """Never lowers a priority: _raise_to('Medium', 'High') -> 'High'."""
    return min(priority, floor, key=PRIORITIES.index)


def make_title(message, limit=70):
    """A short ticket title from the user's first message."""
    text = re.sub(r"\s+", " ", message).strip()
    text = re.sub(r"^(hi|hello|hey|good morning|good afternoon)[,!. ]+", "", text, flags=re.I)
    text = re.sub(r"^(so |um |i think |please |can you help[ ,.?!]*)", "", text, flags=re.I)
    first = re.split(r"(?<=[.!?])\s|\s(?:and|but) (?:now|i|we)\b", text)[0].strip(" .!?")
    if len(first) > limit:
        first = first[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "..."
    return (first[:1].upper() + first[1:]) or "Help request"
