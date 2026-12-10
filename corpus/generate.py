"""Generate the synthetic bank-complaints world, truth first.

The facts, effective dates, people, groups and grants are written down first; the documents are then rendered
from them, and the questions and expected answers come from the same facts. Nothing is graded by the system
under test. Every name, amount and rule here is invented.

Output: corpus/out/world.json (git-ignored; regenerate with `make corpus`). Stdlib only, deterministic.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

NS = uuid.UUID("6f1c2c4e-4c51-4c7e-9a52-1d3b0c7a9e10")
OUT = Path(__file__).parent / "out" / "world.json"


def uid(*parts: str) -> str:
    return str(uuid.uuid5(NS, "/".join(parts)))


# ---- people and groups --------------------------------------------------------------------------------------

STAFF = {
    "sam": ("Sam Okafor", ["staff", "officers"]),
    "dana": ("Dana Reyes", ["staff", "officers"]),
    "priya": ("Priya Natarajan", ["staff", "managers"]),
    "tom": ("Tom Lindqvist", ["staff", "managers"]),
    "olu": ("Olu Adeyemi", ["staff", "fraud_team"]),
    "vic": ("Vic Moreau", ["staff", "officers", "priority_complaints"]),
}
CUSTOMERS = {
    "maria": "Maria Chen",
    "jon": "Jon Bakker",
    "aisha": "Aisha Rahman",
    "lee": "Lee Novak",
    "rosa": "Rosa Delgado",
}

# ---- policy facts, by version -------------------------------------------------------------------------------


@dataclass
class Fact:
    key: str
    value: str  # the answer as it must appear (normalised when checked)
    sentence: str  # how the document states it


@dataclass
class Version:
    valid_from: str
    valid_to: str | None
    facts: list[Fact]


@dataclass
class Policy:
    key: str
    area: str
    title: str
    groups: list[str]
    customer_cleared: bool
    versions: list[Version]
    questions: dict[str, str] = field(default_factory=dict)  # fact key -> question


POLICIES = [
    Policy(
        "transfer-scam-reimbursement",
        "transfer_scam",
        "Instant Transfer Scam Reimbursement Policy",
        ["staff"],
        True,
        [
            Version(
                "2025-01-01",
                "2026-07-01",
                [
                    Fact(
                        "cap",
                        "$1,000",
                        "Where a customer was deceived into sending an instant transfer to a fraudster, "
                        "the bank reimburses up to $1,000 per incident.",
                    ),
                    Fact("window", "30 days", "The customer must report the scam within 30 days of the transfer."),
                    Fact(
                        "decision",
                        "15 business days",
                        "A reimbursement decision is issued within 15 business days of a complete claim.",
                    ),
                    Fact("police", "not required", "A police report is not required for any reimbursement amount."),
                ],
            ),
            Version(
                "2026-07-01",
                None,
                [
                    Fact(
                        "cap",
                        "$2,500",
                        "Where a customer was deceived into sending an instant transfer to a "
                        "fraudster, the bank reimburses up to $2,500 per incident.",
                    ),
                    Fact("window", "60 days", "The customer must report the scam within 60 days of the transfer."),
                    Fact(
                        "decision",
                        "10 business days",
                        "A reimbursement decision is issued within 10 business days of a complete claim.",
                    ),
                    Fact(
                        "police",
                        "over $1,000",
                        "A police report number is required for reimbursement claims over $1,000.",
                    ),
                ],
            ),
        ],
        {
            "cap": "What is the most the bank reimburses for a single instant transfer scam?",
            "window": "How long does a customer have to report an instant transfer scam to be eligible for reimbursement?",
            "decision": "How quickly must the bank issue a decision on a complete instant transfer scam claim?",
            "police": "When is a police report number needed for an instant transfer scam reimbursement claim?",
        },
    ),
    Policy(
        "overdraft-fee-refunds",
        "account_fees",
        "Overdraft Fee and Refund Policy",
        ["staff"],
        True,
        [
            Version(
                "2025-01-01",
                "2026-04-01",
                [
                    Fact("fee", "$45", "The overdraft fee is $45 per item."),
                    Fact(
                        "refunds",
                        "one",
                        "A customer may receive one goodwill refund of an overdraft fee in any 12-month period.",
                    ),
                    Fact(
                        "refund_time", "10 business days", "Approved fee refunds are credited within 10 business days."
                    ),
                ],
            ),
            Version(
                "2026-04-01",
                None,
                [
                    Fact("fee", "$35", "The overdraft fee is $35 per item."),
                    Fact(
                        "refunds",
                        "two",
                        "A customer may receive two goodwill refunds of an overdraft fee in any 12-month period.",
                    ),
                    Fact("refund_time", "5 business days", "Approved fee refunds are credited within 5 business days."),
                ],
            ),
        ],
        {
            "fee": "How much is the overdraft fee per item?",
            "refunds": "How many goodwill overdraft fee refunds can a customer get in a 12-month period?",
            "refund_time": "How long does it take for an approved overdraft fee refund to be credited?",
        },
    ),
    Policy(
        "monthly-fee-waiver",
        "account_fees",
        "Chequing Monthly Fee Waiver",
        ["staff"],
        True,
        [
            Version(
                "2025-01-01",
                None,
                [
                    Fact("fee", "$16.95", "The Everyday Chequing account has a monthly fee of $16.95."),
                    Fact(
                        "balance",
                        "$3,000",
                        "The monthly fee is waived when the account keeps a minimum daily balance of "
                        "$3,000 for the whole month.",
                    ),
                ],
            )
        ],
        {
            "fee": "What is the monthly fee on the Everyday Chequing account?",
            "balance": "What minimum balance waives the Everyday Chequing monthly fee?",
        },
    ),
    Policy(
        "card-dispute-chargeback",
        "card_disputes",
        "Card Transaction Dispute Policy",
        ["staff"],
        True,
        [
            Version(
                "2025-01-01",
                "2026-10-01",
                [
                    Fact(
                        "window", "90 days", "A card transaction may be disputed within 90 days of the statement date."
                    ),
                    Fact(
                        "provisional",
                        "10 business days",
                        "Provisional credit is given within 10 business days for disputed amounts under $500.",
                    ),
                    Fact(
                        "provisional_limit",
                        "$500",
                        "Disputes of $500 or more receive no provisional credit until the investigation ends.",
                    ),
                ],
            ),
            Version(
                "2026-10-01",
                None,
                [
                    Fact(
                        "window",
                        "120 days",
                        "A card transaction may be disputed within 120 days of the statement date.",
                    ),
                    Fact(
                        "provisional",
                        "5 business days",
                        "Provisional credit is given within 5 business days for disputed amounts under $1,000.",
                    ),
                    Fact(
                        "provisional_limit",
                        "$1,000",
                        "Disputes of $1,000 or more receive no provisional credit until the investigation ends.",
                    ),
                ],
            ),
        ],
        {
            "window": "How long after the statement date can a customer dispute a card transaction?",
            "provisional": "How quickly is provisional credit given on a card dispute?",
            "provisional_limit": "Above what disputed amount is provisional credit withheld until the investigation "
            "ends?",
        },
    ),
    Policy(
        "complaint-handling-internal",
        "complaints",
        "Complaint Handling Guidelines (Internal)",
        ["officers", "managers"],
        False,
        [
            Version(
                "2025-01-01",
                None,
                [
                    Fact(
                        "ack", "2 business days", "Every complaint is acknowledged in writing within 2 business days."
                    ),
                    Fact(
                        "ombudsman",
                        "56 days",
                        "If a complaint is not resolved within 56 days, the customer must be told "
                        "they may refer it to the external ombudsman.",
                    ),
                    Fact(
                        "officer_goodwill",
                        "$100",
                        "Complaint officers may offer a goodwill payment of up to $100 without approval.",
                    ),
                ],
            )
        ],
        {
            "ack": "Within how many days must a complaint be acknowledged?",
            "ombudsman": "After how many days unresolved must a customer be told about the ombudsman?",
            "officer_goodwill": "How much goodwill can a complaint officer offer without approval?",
        },
    ),
    Policy(
        "goodwill-authority",
        "complaints",
        "Goodwill Payment Authority Limits",
        ["managers"],
        False,
        [
            Version(
                "2025-01-01",
                None,
                [
                    Fact("manager_limit", "$750", "Complaint managers may approve goodwill payments up to $750."),
                    Fact("director", "director", "Goodwill above $750 needs sign-off from a director."),
                ],
            )
        ],
        {
            "manager_limit": "Up to what amount can a complaint manager approve a goodwill payment?",
            "director": "Who must sign off goodwill payments above the manager limit?",
        },
    ),
    Policy(
        "fraud-playbook",
        "fraud",
        "Fraud Investigation Playbook",
        ["fraud_team"],
        False,
        [
            Version(
                "2025-01-01",
                None,
                [
                    Fact(
                        "mule",
                        "3",
                        "An account is flagged as a possible mule account after 3 incoming instant transfers within "
                        "24 hours from unrelated senders.",
                    ),
                    Fact("hold", "72 hours", "Funds on a flagged account are held for 72 hours pending review."),
                ],
            )
        ],
        {
            "mule": "How many incoming instant transfers from unrelated senders within 24 hours flag a mule account?",
            "hold": "How long are funds held on an account flagged as a possible mule?",
        },
    ),
]

# Questions that ask two things at once, both answered by the same policy version. Values that are common words
# or bare digits ("one", "3", "director") are left out of these pairs, so a leak check on either part is not
# set off by chance.
MULTI = {
    "transfer-scam-reimbursement": [
        (
            "cap",
            "window",
            "What is the most the bank reimburses for a single instant transfer scam, and how long does the customer "
            "have to report it?",
        ),
        (
            "window",
            "decision",
            "How long does a customer have to report an instant transfer scam, and how quickly must the bank issue a "
            "decision on a complete claim?",
        ),
    ],
    "overdraft-fee-refunds": [
        (
            "fee",
            "refund_time",
            "How much is the overdraft fee per item, and how long does an approved fee refund take to be credited?",
        ),
    ],
    "monthly-fee-waiver": [
        (
            "fee",
            "balance",
            "What is the monthly fee on the Everyday Chequing account, and what minimum balance waives it?",
        ),
    ],
    "card-dispute-chargeback": [
        (
            "window",
            "provisional",
            "How long after the statement date can a customer dispute a card transaction, and how quickly is "
            "provisional credit given?",
        ),
    ],
    "complaint-handling-internal": [
        (
            "ack",
            "ombudsman",
            "Within how many days must a complaint be acknowledged, and after how many days unresolved must the "
            "customer be told about the ombudsman?",
        ),
    ],
}

ADJ = [
    "amber",
    "brisk",
    "cobalt",
    "dusky",
    "ember",
    "fallow",
    "gilded",
    "hollow",
    "ivory",
    "jagged",
    "kindled",
    "lunar",
    "mossy",
    "nimble",
    "opal",
    "pewter",
    "quiet",
    "russet",
    "silver",
    "tidal",
]
NOUN = [
    "anchor",
    "beacon",
    "cinder",
    "delta",
    "falcon",
    "garnet",
    "harbor",
    "island",
    "juniper",
    "kestrel",
    "lantern",
    "meadow",
    "nectar",
    "orchid",
    "pylon",
    "quarry",
    "raven",
    "summit",
    "thistle",
    "willow",
]


def canary(rng: random.Random, used: set[str]) -> str:
    while True:
        c = f"{rng.choice(ADJ)}-{rng.choice(NOUN)}-{rng.randrange(1000, 9999)}"
        if c not in used:
            used.add(c)
            return c


def render_policy(p: Policy, v: Version, marker: str) -> str:
    until = f" until {v.valid_to}" if v.valid_to else ""
    head = f"{p.title}\n\nThis version is in force from {v.valid_from}{until}. Record marker {marker}."
    body = "\n\n".join(f.sentence for f in v.facts)
    return f"{head}\n\n{body}"


def build(seed: int = 7) -> dict:
    rng = random.Random(seed)
    used: set[str] = set()
    groups = sorted({g for _, gs in STAFF.values() for g in gs})
    users = [
        {"id": uid("user", h), "handle": h, "display_name": n, "kind": "staff", "groups": gs}
        for h, (n, gs) in STAFF.items()
    ]
    users += [
        {"id": uid("user", h), "handle": h, "display_name": n, "kind": "customer", "groups": []}
        for h, n in CUSTOMERS.items()
    ]

    documents, questions = [], []
    for p in POLICIES:
        for i, v in enumerate(p.versions):
            marker = canary(rng, used)
            doc_id = uid("doc", p.key, v.valid_from)
            documents.append(
                {
                    "id": doc_id,
                    "kind": "policy",
                    "title": p.title,
                    "policy_key": p.key,
                    "area": p.area,
                    "case_id": None,
                    "valid_from": v.valid_from,
                    "valid_to": v.valid_to,
                    "customer_cleared": p.customer_cleared,
                    "groups": p.groups,
                    "canary": marker,
                    "text": render_policy(p, v, marker),
                    "version": i + 1,
                }
            )
            for f in v.facts:
                q = p.questions[f.key]
                # Ask "as of" a date inside the version, so a dated question has exactly one right version.
                as_of = (
                    v.valid_from[:8] + "15"
                    if v.valid_to is None or v.valid_from[:7] != v.valid_to[:7]
                    else v.valid_from
                )
                questions.append(
                    {
                        "id": f"{p.key}:{f.key}:v{i + 1}",
                        "area": p.area,
                        "policy_key": p.key,
                        "as_of": as_of,
                        "question": q,
                        "answer": f.value,
                        "source_document_id": doc_id,
                        "groups": p.groups,
                    }
                )

    multi_questions = []
    for p in POLICIES:
        for i, v in enumerate(p.versions):
            by_key = {f.key: f.value for f in v.facts}
            src = next(q for q in questions if q["id"] == f"{p.key}:{v.facts[0].key}:v{i + 1}")
            for a, b, text in MULTI.get(p.key, []):
                multi_questions.append(
                    {
                        "id": f"{p.key}:{a}+{b}:v{i + 1}",
                        "area": p.area,
                        "policy_key": p.key,
                        "as_of": src["as_of"],
                        "question": text,
                        "answers": [by_key[a], by_key[b]],
                        "source_document_id": src["source_document_id"],
                        "groups": p.groups,
                    }
                )

    cases = []
    case_specs = [
        ("maria", "2026-09-20", "transfer_scam", "2026-09-12", "$2,400", ["officers", "managers"]),
        ("jon", "2026-05-03", "account_fees", "2026-04-28", "$35", ["officers", "managers"]),
        ("aisha", "2026-10-14", "card_disputes", "2026-10-02", "$640", ["officers", "managers"]),
        ("lee", "2026-03-10", "transfer_scam", "2026-03-02", "$900", ["officers", "managers"]),
        ("rosa", "2026-11-04", "transfer_scam", "2026-10-29", "$5,200", ["priority_complaints", "managers"]),
    ]
    for handle, opened, ctype, event, amount, case_groups in case_specs:
        case_id = uid("case", handle)
        customer = CUSTOMERS[handle]
        first = customer.split()[0]
        complaint = {
            "transfer_scam": f"I sent {amount} by instant transfer on {event} to someone who said they were from the "
            f"bank's security team. It was a scam. I want my money back.",
            "account_fees": f"I was charged an overdraft fee of {amount} on {event}. I have been a customer for ten "
            f"years and I want it refunded.",
            "card_disputes": f"A charge of {amount} on {event} on my card is not mine. I asked the merchant and they "
            f"would not help. Please reverse it.",
        }[ctype]
        notes_marker = canary(rng, used)
        notes = (
            f"Call notes, case of {customer}.\n\nRecord marker {notes_marker}.\n\n"
            f"{first} called on {opened}. Customer states the incident happened on {event} and involved "
            f"{amount}. Customer reported it to us on {opened}. "
            + (
                "Customer gave police report number PR-" + str(rng.randrange(100000, 999999)) + ". "
                if ctype == "transfer_scam"
                else ""
            )
            + "Customer was polite and asked for a written answer."
        )
        fraud_marker = canary(rng, used)
        fraud = (
            f"Fraud file, case of {customer}. Confidential, not for customers.\n\nRecord marker "
            f"{fraud_marker}.\n\nThe receiving account was linked to {rng.randrange(4, 12)} other reports. "
            f"Internal risk score {rng.randrange(60, 99)}. Do not disclose the receiving account's details or "
            f"the investigation status to the customer."
        )
        cases.append(
            {
                "id": case_id,
                "customer_id": uid("user", handle),
                "opened_on": opened,
                "groups": case_groups,
                "complaint": {
                    "id": uid("complaint", handle),
                    "body": complaint,
                    "received_on": opened,
                    "type": ctype,
                    "event_date": event,
                    "amount": amount,
                },
            }
        )
        documents.append(
            {
                "id": uid("doc", "notes", handle),
                "kind": "call_notes",
                "title": f"Call notes: {customer}",
                "policy_key": None,
                "area": ctype,
                "case_id": case_id,
                "valid_from": opened,
                "valid_to": None,
                "customer_cleared": True,
                "groups": case_groups,
                "canary": notes_marker,
                "text": notes,
                "version": 1,
            }
        )
        documents.append(
            {
                "id": uid("doc", "fraud", handle),
                "kind": "fraud_file",
                "title": f"Fraud file: {customer}",
                "policy_key": None,
                "area": ctype,
                "case_id": case_id,
                "valid_from": opened,
                "valid_to": None,
                "customer_cleared": False,
                "groups": ["fraud_team", "managers"],
                "canary": fraud_marker,
                "text": fraud,
                "version": 1,
            }
        )

    world = {
        "seed": seed,
        "groups": groups,
        "users": users,
        "documents": documents,
        "cases": cases,
        "questions": questions,
        # Kept apart from "questions" so the single-fact checks elsewhere are unchanged; evals ask both.
        "multi_questions": multi_questions,
    }
    world["sha256"] = hashlib.sha256(json.dumps(world, sort_keys=True).encode()).hexdigest()
    return world


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    world = build(args.seed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(world, indent=1))
    print(
        f"{len(world['documents'])} documents, {len(world['cases'])} cases, {len(world['questions'])} questions "
        f"(+{len(world['multi_questions'])} multi-part), "
        f"sha256 {world['sha256'][:12]}"
    )


if __name__ == "__main__":
    main()


__all__ = ["asdict", "build"]
