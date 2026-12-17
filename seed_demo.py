"""
Fills the agent console with sample chats, so there is something to look at on first run.

    python seed_demo.py

Every chat goes through the real offline agent (the same code the chat page uses), so the
tickets, triage notes and console numbers are all genuine results of the agent's rules.
Run it once. Running it again adds another set of chats.
"""
import os

from app import create_app

# (employee, messages they send, one at a time)
DEMO_CHATS = [
    ("Maria Lopez", ["I'm locked out of my account after typing my password wrong", "That fixed it"]),
    ("James Carter", ["The front desk printer is jammed and patients are waiting to check in", "That fixed it"]),
    ("Robert Chen", ["My computer says the printer is offline but it's on", "Still not working",
                     "The screen on the printer shows error 49.4C02"]),
    ("Hannah Kim", ["my second monitor says no signal", "That fixed it"]),
    ("Emily Davis", ["Outlook says my mailbox is full and I can't send", "That fixed it"]),
    ("Dr. Amir Haddad", ["The X-ray computer in operatory 3 won't turn on and we have a patient in the chair"]),
    ("Luis Garcia", ["My laptop is really slow and programs keep freezing", "No, still slow after a restart"]),
    ("Chloe Martin", ["I got a new phone and my authenticator codes don't work anymore", "That fixed it"]),
    ("Marcus Reed", ["I clicked a link in a weird email and typed my password"]),
    ("Diana Walsh", ["We have a new dental assistant starting Monday please set up their account",
                     "Her name is Jamie Park, she needs email and the patient records system"]),
    ("Aisha Khan", ["The wifi keeps dropping on my laptop", "That fixed it"]),
    ("Sofia Rossi", ["I get network path not found when I open the S drive", "That fixed it"]),
    ("Owen Hughes", ["The VPN won't connect from home", "Still not working"]),
    ("Grace Liu", ["My PC has been stuck on working on updates 30% for an hour", "That fixed it"]),
    ("Peter Novak", ["Today is Sam's last day please disable his access"]),
    ("Tyler Brooks", ["forgot my password for email", "That fixed it"]),
    ("Nina Patel", ["Windows says my password expired and I don't remember the old one", "That fixed it"]),
    ("Samuel Price", ["The imaging software crashes every time I open a patient x-ray", "Still not working"]),
    ("Zoe Turner", ["I need Adobe Acrobat installed to edit insurance forms"]),
    ("Rachel Adams", ["I'm not getting emails from the insurance company anymore", "Still not working",
                      "The sender is claims@deltadental.example and it stopped on Monday"]),
    ("Olivia Wright", ["A few keys on my keyboard stopped working", "That fixed it"]),
    ("Victor Nguyen", ["The internet is down at the whole front desk and we can't check patients in"]),
    ("Leah Foster", ["I got an email asking me to confirm my password is it real", "That fixed it"]),
    ("Isaac Bell", ["The label printer in the lab keeps printing blank pages", "Still not working"]),
    ("Daniel Moore", ["help"]),
    ("Mark Sullivan", ["outlook keeps asking for my password over and over", "That fixed it"]),
    ("Ethan Ward", ["the touchpad on my laptop stopped responding"]),
    ("Dr. Laura Bennett", ["Teams keeps freezing during calls"]),
]


def main():
    app = create_app()
    client = app.test_client()
    with app.app_context():
        from agent import helpdesk
        with helpdesk.open_db(app.config["DB_PATH"]) as conn:
            ids = {r["full_name"]: r["requester_id"] for r in helpdesk.requesters(conn)}
    outcomes = {}
    for name, messages in DEMO_CHATS:
        conversation_id = None
        for message in messages:
            r = client.post("/api/chat", json={"message": message, "requester_id": ids[name],
                                               "conversation_id": conversation_id}).get_json()
            conversation_id = r["conversation_id"]
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    print(f"Added {len(DEMO_CHATS)} sample chats to {os.path.basename(app.config['DB_PATH'])}: "
          + ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in outcomes.items()))


if __name__ == "__main__":
    main()
