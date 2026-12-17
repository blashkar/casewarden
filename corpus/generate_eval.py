"""Generate the evaluation world: the core world (generate.py) plus a larger, harder corpus, truth first.

The core world stays small, because the tests, the demo and the browser tests are written against it. The
evaluation needs a corpus where retrieval can fail, so this one adds:

- **Families of near-duplicate documents.** Each family has three to six products whose documents share one
  structure and one vocabulary and differ only in the product name and the values: the right answer sits next
  to several documents that look the same.
- **Several versions per product** (three to five), with boundaries on arbitrary days, and a change-history
  paragraph that states the previous value beside the current one, and for every fact a lookalike sentence
  about the same product with a related but different value (a bonus rate beside the rate).
- **Long documents with decoy paragraphs:** purpose, scope, exceptions, related documents (which name the other
  products), and a "customers often ask about X" line that matches the question's words but holds no answer.
- **About a hundred cases,** each with call notes and a fraud file in similar words, which are always eligible
  for retrieval and so compete with every policy question.
- **Harder questions:** paraphrases that avoid the document's words; alias questions that describe the product
  instead of naming it, so the description has to be linked to the product; as-of dates on the first and last day
  of a version; facts placed anywhere in the document, inside ordinary prose; and two-part questions.
- **Permissions:** two families are restricted (internal procedures, fraud controls), so they produce forbidden
  questions, single and two-part.
- **A held-out family** (card programmes): its documents are in the corpus, but no development question asks
  about it. The held-out set in docs/preregistration.md is the only thing that will.

Every expected value is checked to appear, as a whole value, in no document outside its own product, so grading
by string match cannot be passed by quoting the wrong document. Output: corpus/out/world-eval.json (git-ignored).
Stdlib only, deterministic for a given seed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import generate as core  # noqa: E402 - the core generator sits beside this file

OUT = Path(__file__).parent / "out" / "world-eval.json"
LAST_START = date(2026, 9, 30)  # no version starts later, so every as-of date is in the past of the demo
OPEN_END_DAYS = 60  # the "middle" of a version still in force is this many days after it starts


# ---- values ---------------------------------------------------------------------------------------------------

_NUM_WORD = r"[0-9A-Za-z]"


def mentions(text: str, value: str) -> bool:
    """`value` appears in `text` as a whole value: "$35" is not in "$350", nor "5 days" in "15 days". The same
    rule as casewarden.metrics.mentions, duplicated so this generator stays stdlib only."""
    pattern = rf"(?<!{_NUM_WORD})(?<![0-9][.,:]){re.escape(value.casefold())}(?!{_NUM_WORD}|[.,:][0-9])"
    return re.search(pattern, " ".join(text.casefold().split())) is not None


def _money(n: int, cents: int | None = None) -> str:
    return f"${n:,}" + (f".{cents:02d}" if cents is not None else "")


class Values:
    """Draws values no other product uses. Values already in the core world, as answers or anywhere in its
    documents' text, are never drawn."""

    def __init__(self, rng: random.Random, reserved: set[str], texts: list[str]):
        self.rng = rng
        self.used = {v.casefold() for v in reserved}
        self.texts = texts

    def draw(self, kind: str) -> str:
        for _ in range(1000):
            v = self._one(kind)
            if v.casefold() not in self.used and not any(mentions(t, v) for t in self.texts):
                self.used.add(v.casefold())
                return v
        raise RuntimeError(f"value pool for {kind} is exhausted")

    def _one(self, kind: str) -> str:
        r = self.rng
        match kind:
            case "rate":
                return f"{r.randrange(25, 495) / 100:.2f}%"
            case "fx":
                return f"{r.randrange(100, 350) / 100:.2f}%"
            case "deposit":
                return _money(r.randrange(20, 100) * 5)
            case "small_fee":
                return _money(r.randrange(1, 25), r.choice([15, 25, 40, 50, 75, 95]))
            case "annual_fee":
                return _money(r.randrange(19, 250))
            case "daily_limit":
                return _money(r.randrange(8, 120) * 250)
            case "threshold":
                return _money(r.randrange(6, 90) * 125)
            case "offer":
                return _money(r.randrange(12, 160) * 25)
            case "amount":  # case amounts in complaints and notes
                return _money(r.randrange(120, 9000))
            case "months":
                return f"{r.randrange(9, 72)} months"
            case "retain":
                return f"{r.randrange(4, 60) * 6} months"
            case "hours":
                return f"{r.randrange(4, 320)} hours"
            case "minutes":
                return f"{r.randrange(3, 96) * 5} minutes"
            case "days":
                return f"{r.randrange(14, 120)} days"
            case "bdays":
                return f"{r.randrange(4, 150)} business days"
            case "cutoff":
                return f"{r.randrange(1, 12)}:{r.choice(['05', '10', '20', '25', '35', '40', '50', '55'])} {r.choice(['am', 'pm'])}"
        raise ValueError(kind)


# ---- families -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FactSpec:
    key: str
    label: str  # how the change history and the decoy line name it
    kind: str  # the value pool
    sentence: str  # with {product} and {value}
    canonical: str  # the question in the document's own words, with {product}
    paraphrase: str  # the same question in other words


@dataclass(frozen=True)
class Family:
    key: str
    area: str
    title: str  # with {product}
    products: tuple[str, ...]
    groups: tuple[str, ...]
    customer_cleared: bool
    held_out: bool
    owner: str
    facts: tuple[FactSpec, ...]


FAMILIES = (
    Family(
        "savings",
        "account_products",
        "{product} Account Terms",
        (
            "Everyday Savings",
            "High Interest Savings",
            "Youth Savings",
            "Tax-Free Savings",
            "Student Savings",
            "Notice Savings",
        ),
        ("staff",),
        True,
        False,
        "deposit products",
        (
            FactSpec(
                "rate",
                "interest rate",
                "rate",
                "The {product} account earns interest at {value} a year, calculated daily and paid monthly.",
                "What interest rate does the {product} account pay?",
                "How much does money kept in a {product} account earn each year?",
            ),
            FactSpec(
                "deposit",
                "minimum opening deposit",
                "deposit",
                "A {product} account can be opened with a minimum deposit of {value}.",
                "What is the minimum deposit to open a {product} account?",
                "How much does a customer have to put in to start a {product} account?",
            ),
            FactSpec(
                "withdrawal_fee",
                "fee for each extra withdrawal",
                "small_fee",
                "Each withdrawal from a {product} account beyond the free monthly allowance costs {value}.",
                "What does the {product} account charge for a withdrawal beyond the free monthly allowance?",
                "If a {product} customer takes money out more often than the month's allowance covers, what is each "
                "extra one charged?",
            ),
            FactSpec(
                "dormant",
                "dormancy period",
                "months",
                "A {product} account with no customer activity for {value} is classed as dormant.",
                "After how long without activity is a {product} account classed as dormant?",
                "How long can a {product} account sit untouched before the bank treats it as inactive?",
            ),
        ),
    ),
    Family(
        "channels",
        "service_channels",
        "{product} Service Standard",
        ("Online Banking", "Mobile App", "Telephone Banking", "Branch Counter", "Video Banking", "Text Banking"),
        ("staff",),
        True,
        False,
        "service channels",
        (
            FactSpec(
                "limit",
                "daily limit on transfers to other people",
                "daily_limit",
                "Through {product}, customers may transfer up to {value} a day to other people.",
                "What is the daily limit on transfers to other people through {product}?",
                "How much can a customer send to someone else in one day using {product}?",
            ),
            FactSpec(
                "cutoff",
                "same-day cut-off time",
                "cutoff",
                "Payments submitted through {product} before {value} on a business day are processed the same day.",
                "What is the same-day cut-off time for payments submitted through {product}?",
                "By what time does a {product} payment have to go in to be handled on the day it is made?",
            ),
            FactSpec(
                "escalation",
                "escalation time for service requests",
                "hours",
                "Unresolved {product} service requests are escalated after {value}.",
                "After how long is an unresolved {product} service request escalated?",
                "How long can a {product} service request stay open before it is passed up the line?",
            ),
            FactSpec(
                "reply",
                "reply time for written enquiries",
                "bdays",
                "Written enquiries received through {product} are answered within {value}.",
                "Within what time are written enquiries received through {product} answered?",
                "If someone writes in via {product}, how soon should they hear back?",
            ),
        ),
    ),
    Family(
        "cards",
        "card_programmes",
        "{product} Terms",
        ("Classic Credit Card", "Travel Rewards Card", "Cash Back Card"),
        ("staff",),
        True,
        True,
        "card products",
        (
            FactSpec(
                "annual_fee",
                "annual fee",
                "annual_fee",
                "The {product} has an annual fee of {value}.",
                "What is the annual fee on the {product}?",
                "How much does it cost each year to hold the {product}?",
            ),
            FactSpec(
                "fx",
                "foreign currency fee",
                "fx",
                "Purchases in a foreign currency on the {product} carry a fee of {value} of the converted amount.",
                "What fee applies to foreign currency purchases on the {product}?",
                "What extra percentage is charged when the {product} is used abroad?",
            ),
            FactSpec(
                "grace",
                "interest-free period",
                "days",
                "New purchases on the {product} are interest-free for {value} after the statement date when the "
                "balance is paid in full.",
                "How long are new purchases on the {product} interest-free after the statement date?",
                "How long after the statement can a {product} holder pay in full without being charged interest?",
            ),
            FactSpec(
                "replacement",
                "replacement time for a lost card",
                "bdays",
                "A lost or stolen {product} is replaced within {value}.",
                "Within what time is a lost or stolen {product} replaced?",
                "How soon does a customer get a new {product} after losing theirs?",
            ),
        ),
    ),
    Family(
        "complaint_procedures",
        "internal_procedures",
        "{product} (Internal)",
        (
            "Branch Complaint Procedure",
            "Telephone Complaint Procedure",
            "Online Complaint Procedure",
            "Social Media Complaint Procedure",
            "Written Complaint Procedure",
        ),
        ("officers", "managers"),
        False,
        False,
        "complaint handling",
        (
            FactSpec(
                "callback",
                "call-back time",
                "hours",
                "Under the {product}, a customer who asks for a call back is contacted within {value}.",
                "Under the {product}, within what time is a customer who asks for a call back contacted?",
                "When a customer under the {product} wants us to ring them, how quickly must someone do it?",
            ),
            FactSpec(
                "team_leader",
                "escalation to a team leader",
                "bdays",
                "A complaint handled under the {product} that is still open after {value} is escalated to a team "
                "leader.",
                "After how long is a complaint under the {product} escalated to a team leader?",
                "How long can a complaint under the {product} stay unresolved before a team leader takes it over?",
            ),
            FactSpec(
                "retention",
                "record retention period",
                "retain",
                "Records created under the {product} are kept for {value} after the complaint closes.",
                "How long are records created under the {product} kept after the complaint closes?",
                "Once a complaint under the {product} is closed, how long do we hold on to its records?",
            ),
            FactSpec(
                "sign_off",
                "offer needing sign-off",
                "offer",
                "Any offer above {value} under the {product} needs a team leader's sign-off.",
                "Above what amount does an offer under the {product} need a team leader's sign-off?",
                "What is the largest offer staff can make under the {product} without a team leader agreeing?",
            ),
        ),
    ),
    Family(
        "fraud_controls",
        "fraud_controls",
        "{product} Standard",
        (
            "New Payee Control",
            "Card-Not-Present Control",
            "Account Takeover Control",
            "Large Cash Withdrawal Control",
            "SIM Swap Control",
        ),
        ("fraud_team",),
        False,
        False,
        "fraud prevention",
        (
            FactSpec(
                "hold",
                "payment hold",
                "hours",
                "When the {product} is triggered, outgoing payments are held for {value}.",
                "How long are outgoing payments held when the {product} is triggered?",
                "Once the {product} fires, for how long is money stopped from leaving the account?",
            ),
            FactSpec(
                "trigger",
                "trigger amount",
                "threshold",
                "The {product} is triggered by a single payment above {value}.",
                "What single payment amount triggers the {product}?",
                "How big does one payment have to be before the {product} kicks in?",
            ),
            FactSpec(
                "review",
                "analyst review time",
                "minutes",
                "Alerts raised by the {product} are reviewed by an analyst within {value}.",
                "Within what time are alerts raised by the {product} reviewed by an analyst?",
                "How fast must an analyst look at an alert from the {product}?",
            ),
        ),
    ),
)

# Each product is also described without its name. An alias question uses the description only, so answering it
# means linking the description (stated once, in a scope paragraph) to the product whose document holds the fact.
ALIASES = {
    "Everyday Savings": "the instant-access savings account with no conditions attached",
    "High Interest Savings": "the savings account meant for larger balances",
    "Youth Savings": "the savings account for customers under 18",
    "Tax-Free Savings": "the savings account whose interest is sheltered from tax",
    "Online Banking": "the bank's website",
    "Mobile App": "the banking app on customers' phones",
    "Telephone Banking": "the bank's phone line",
    "Branch Counter": "face-to-face service at a branch",
    "Video Banking": "appointments with staff over a video call",
    "Text Banking": "the bank's service by text message",
    "Student Savings": "the savings account for students in full-time education",
    "Notice Savings": "the savings account that needs advance warning before money is taken out",
    "Social Media Complaint Procedure": "the procedure for complaints made through social media",
    "Written Complaint Procedure": "the procedure for complaints made by letter",
    "Large Cash Withdrawal Control": "the control on taking out large amounts of cash",
    "SIM Swap Control": "the control that reacts when a customer's phone number moves to a new SIM card",
    "Classic Credit Card": "the basic credit card with no rewards",
    "Travel Rewards Card": "the credit card that earns points for travel",
    "Cash Back Card": "the credit card that pays a share of spending back",
    "Branch Complaint Procedure": "the procedure for complaints made in person",
    "Telephone Complaint Procedure": "the procedure for complaints made by phone",
    "Online Complaint Procedure": "the procedure for complaints made through digital channels",
    "New Payee Control": "the control on payments to someone the customer has never paid before",
    "Card-Not-Present Control": "the control on card purchases made online or by phone",
    "Account Takeover Control": "the control that detects someone else taking over a customer's login",
}
ALIAS_QUESTIONS = {
    ("savings", "rate"): "What interest rate does {alias} pay?",
    ("savings", "deposit"): "What is the minimum deposit to open {alias}?",
    ("savings", "withdrawal_fee"): "What does {alias} charge for a withdrawal beyond the free monthly allowance?",
    ("savings", "dormant"): "After how long without activity is {alias} classed as dormant?",
    ("channels", "limit"): "What is the daily limit on transfers to other people through {alias}?",
    ("channels", "cutoff"): "What is the same-day cut-off time for payments submitted through {alias}?",
    ("channels", "escalation"): "After how long is an unresolved service request about {alias} escalated?",
    ("channels", "reply"): "Within what time are written enquiries received through {alias} answered?",
    ("complaint_procedures", "callback"): "Under {alias}, within what time is a customer who asks for a call back "
    "contacted?",
    ("complaint_procedures", "team_leader"): "After how long is a complaint under {alias} escalated to a team leader?",
    ("complaint_procedures", "retention"): "How long are records created under {alias} kept after the complaint "
    "closes?",
    ("complaint_procedures", "sign_off"): "Above what amount does an offer under {alias} need a team leader's "
    "sign-off?",
    ("fraud_controls", "hold"): "How long are outgoing payments held when {alias} is triggered?",
    ("fraud_controls", "trigger"): "What single payment amount triggers {alias}?",
    ("fraud_controls", "review"): "Within what time are alerts raised by {alias} reviewed by an analyst?",
}
# Each fact has a lookalike in the same document: the same product, a related attribute, a different value (a
# bonus rate beside the rate, a cap on own-account transfers beside the limit on transfers to others). Answering
# with it is wrong, and retrieval has to rank the right paragraph above it.
RELATED = {
    ("savings", "rate"): (
        "rate",
        "A bonus rate of {value} a year applies to new {product} balances for the first three months only.",
    ),
    ("savings", "deposit"): (
        "deposit",
        "Customers moving a {product} account from another bank must bring at least {value} across.",
    ),
    ("savings", "withdrawal_fee"): ("small_fee", "Closing a {product} account in its first year costs {value}."),
    ("savings", "dormant"): ("months", "Paper statements for a {product} account stop after {value} without a login."),
    ("channels", "limit"): (
        "daily_limit",
        "Transfers between a customer's own accounts through {product} are capped at {value} a day.",
    ),
    ("channels", "cutoff"): (
        "cutoff",
        "International payments through {product} must be submitted before {value} to leave the same day.",
    ),
    ("channels", "escalation"): ("hours", "Complaints raised through {product} are escalated after {value}."),
    ("channels", "reply"): ("bdays", "Requests through {product} for a copy of a statement are met within {value}."),
    ("cards", "annual_fee"): ("annual_fee", "An additional cardholder on the {product} costs {value} a year."),
    ("cards", "fx"): ("fx", "Cash withdrawals in a foreign currency on the {product} carry a fee of {value}."),
    ("cards", "grace"): ("days", "A missed payment on the {product} is reported to credit agencies after {value}."),
    ("cards", "replacement"): ("bdays", "An upgraded {product} is sent within {value} of the request."),
    ("complaint_procedures", "callback"): (
        "hours",
        "Under the {product}, an acknowledgement letter is sent within {value}.",
    ),
    ("complaint_procedures", "team_leader"): (
        "bdays",
        "A complaint under the {product} is referred to a manager after {value}.",
    ),
    ("complaint_procedures", "retention"): ("retain", "Call recordings made under the {product} are kept for {value}."),
    ("complaint_procedures", "sign_off"): (
        "offer",
        "Under the {product}, staff may offer up to {value} on the spot without paperwork.",
    ),
    ("fraud_controls", "hold"): ("hours", "When the {product} is triggered, incoming payments are held for {value}."),
    ("fraud_controls", "trigger"): (
        "threshold",
        "The {product} is also triggered by several payments within an hour that add up to more than {value}.",
    ),
    ("fraud_controls", "review"): ("minutes", "Customers flagged by the {product} are called within {value}."),
}

# Facts sit inside ordinary prose rather than alone in a paragraph, as in real documents; the extra sentences dilute
# the paragraph's embedding and its words. None holds a number, so none can be mistaken for an answer.
FILLERS = (
    "This applies to personal customers; business customers follow their own terms.",
    "Staff record the outcome in the case file on the same day.",
    "The figure is reviewed whenever the pricing committee meets.",
    "Customers are told about it before they agree to the terms.",
    "Where a customer is in financial difficulty, staff consider whether an exception would be fair.",
    "Any change is announced to customers in advance and published on the website.",
    "Joint holders are treated as a single customer for this purpose.",
    "Staff never promise a different figure, even informally.",
)

DECOYS = (
    "This document sets out the standards for the {family_owner} it covers. It applies to every member of staff "
    "who deals with customers about {product}.",
    "In this document a business day is any weekday that is not a public holiday, and a customer is any person "
    "who uses or has applied for {product}.",
    "Exceptions to this document need written approval from the {family_owner} policy owner and are recorded in "
    "the exceptions register.",
    "Staff explain these terms to the customer in plain language and confirm that the customer has understood "
    "them before going ahead.",
    "Where this document and a product brochure differ, this document applies, and the brochure is corrected at "
    "its next print run.",
    "This document is reviewed at least once a year, and whenever the law or the {family_owner} strategy changes.",
)


def _related(product: str, products: tuple[str, ...], title: str) -> str:
    others = [title.format(product=p) for p in products if p != product]
    return "Related documents: " + "; ".join(others) + "."


def _faq(fact: FactSpec, product: str) -> str:
    return (
        f"Customers often ask about the {fact.label} for {product}; give the figure stated in this document, "
        "never a figure from memory or from another product."
    )


def _versions(rng: random.Random) -> list[tuple[date, date | None]]:
    n = rng.randrange(3, 6)
    start = date(2024, 1, 1) + timedelta(days=rng.randrange(0, 120))
    spans = []
    for _ in range(n):
        spans.append(start)
        start = start + timedelta(days=rng.randrange(130, 260))
    while spans[-1] > LAST_START:  # squeeze, keeping the order, so the last version starts in the past
        spans = [date(2024, 1, 1) + (s - date(2024, 1, 1)) * 3 // 4 for s in spans]
    return [(s, spans[i + 1] if i + 1 < len(spans) else None) for i, s in enumerate(spans)]


def _as_of(rng: random.Random, start: date, end: date | None) -> tuple[str, date]:
    """An as-of date inside the version: its middle, its first day, or its last day."""
    timing = rng.choices(["mid", "first_day", "last_day"], weights=[2, 1, 1])[0]
    if timing == "first_day":
        return timing, start
    if timing == "last_day" and end is not None:
        return timing, end - timedelta(days=1)
    span = (end - start).days if end else OPEN_END_DAYS * 2
    return "mid", start + timedelta(days=span // 2)


# ---- documents and questions ----------------------------------------------------------------------------------


def _render(
    fam: Family,
    product: str,
    start: date,
    end: date | None,
    marker: str,
    values: dict[str, str],
    previous: dict[str, str] | None,
    rng: random.Random,
) -> str:
    title = fam.title.format(product=product)
    until = f" until {end.isoformat()}" if end else ""
    paras = [f"This version is in force from {start.isoformat()}{until}. Record marker {marker}."]
    body = []
    for f in fam.facts:
        sentence = f.sentence.format(product=product, value=values[f.key])
        before, after = rng.choice([(1, 0), (0, 1), (1, 1), (2, 0), (0, 2)])
        pad = rng.sample(FILLERS, before + after)
        body.append(" ".join([*pad[:before], sentence, *pad[before:]]))
        related = RELATED[(fam.key, f.key)][1].format(product=product, value=values[f"{f.key}~related"])
        body.append(" ".join([rng.choice(FILLERS), related]))
    decoys = [d.format(product=product, family_owner=fam.owner) for d in DECOYS]
    decoys.append(f"{product} is {ALIASES[product]}. Other products have documents of their own.")
    decoys.append(_related(product, fam.products, fam.title))
    decoys += [_faq(f, product) for f in fam.facts]  # one per fact: each fact has a lookalike paragraph
    rng.shuffle(decoys)
    # Facts land anywhere among the decoys, so the answer is not always the first paragraph.
    mixed = decoys[:]
    for sentence in body:
        mixed.insert(rng.randrange(0, len(mixed) + 1), sentence)
    paras += mixed
    if previous:
        changes = [
            f"the {f.label} changed from {previous[f.key]} to {values[f.key]}"
            for f in fam.facts
            if previous[f.key] != values[f.key]
        ]
        paras.append("Changes in this version: " + "; ".join(changes) + ".")
    return "\n\n".join([title, *paras])


def _join(q1: str, q2: str) -> str:
    return f"{q1.rstrip('?')}, and {q2[0].lower()}{q2[1:]}"


def extend(world: dict, seed: int, on_version: Callable[[Version], None] | None = None) -> dict:
    """Add the families, cases and development questions to the core world. `on_version`, if given, is called
    with every policy version and its values (the held-out generator draws its questions from them); it does not
    change the world."""
    rng = random.Random(seed * 1_000_003 + 17)  # noqa: S311 - synthetic data, not security
    reserved = {q["answer"] for q in world["questions"]}
    reserved |= {a for q in world["multi_questions"] for a in q["answers"]}
    reserved |= {c["complaint"]["amount"] for c in world["cases"]}
    pool = Values(rng, reserved, [d["text"] for d in world["documents"]])
    used_markers = {d["canary"] for d in world["documents"]}

    for q in world["questions"]:
        q["tags"] = ["core", "canonical", "mid"]
    for q in world["multi_questions"]:
        q["tags"] = ["core", "canonical", "mid"]

    for fam in FAMILIES:
        for product in fam.products:
            pkey = f"{fam.key}:{core.uid('product', product)[:8]}"
            previous: dict[str, str] | None = None
            values: dict[str, str] = {}
            for i, (start, end) in enumerate(_versions(rng)):
                if previous is None:
                    changed = list(fam.facts)
                    values = {}
                else:  # each new version changes one to all of the facts
                    changed = rng.sample(fam.facts, rng.randrange(1, len(fam.facts) + 1))
                    values = dict(previous)
                for f in changed:  # a fact and its lookalike change together
                    values[f.key] = pool.draw(f.kind)
                    values[f"{f.key}~related"] = pool.draw(RELATED[(fam.key, f.key)][0])
                marker = core.canary(rng, used_markers)
                doc_id = core.uid("doc", pkey, start.isoformat())
                world["documents"].append(
                    {
                        "id": doc_id,
                        "kind": "policy",
                        "title": fam.title.format(product=product),
                        "policy_key": pkey,
                        "area": fam.area,
                        "case_id": None,
                        "valid_from": start.isoformat(),
                        "valid_to": end.isoformat() if end else None,
                        "customer_cleared": fam.customer_cleared,
                        "groups": list(fam.groups),
                        "canary": marker,
                        "text": _render(fam, product, start, end, marker, values, previous, rng),
                        "version": i + 1,
                    }
                )
                if not fam.held_out:
                    _questions(world, rng, fam, product, pkey, doc_id, start, end, values, i)
                if on_version:
                    on_version(Version(fam, product, pkey, doc_id, start, end, dict(values), i))
                previous = values

    _cases(world, rng, pool, used_markers)
    world["scale"] = "eval"
    world["held_out_areas"] = sorted(f.area for f in FAMILIES if f.held_out)
    _check(world)
    world.pop("sha256", None)
    world["sha256"] = hashlib.sha256(json.dumps(world, sort_keys=True).encode()).hexdigest()
    return world


@dataclass(frozen=True)
class Version:
    """One dated version of one product's policy, with the values it states."""

    family: Family
    product: str
    policy_key: str
    document_id: str
    start: date
    end: date | None
    values: dict[str, str]
    index: int


def _questions(world, rng, fam, product, pkey, doc_id, start, end, values, i) -> None:  # noqa: ANN001
    base = {"area": fam.area, "policy_key": pkey, "source_document_id": doc_id, "groups": list(fam.groups)}
    for f in rng.sample(fam.facts, 2):
        phrasing = rng.choice(["canonical", "paraphrase", "alias"])
        timing, as_of = _as_of(rng, start, end)
        if phrasing == "alias":
            text = ALIAS_QUESTIONS[(fam.key, f.key)].format(alias=ALIASES[product])
        else:
            text = (f.canonical if phrasing == "canonical" else f.paraphrase).format(product=product)
        world["questions"].append(
            base
            | {
                "id": f"{pkey}:{f.key}:v{i + 1}",
                "as_of": as_of.isoformat(),
                "question": text,
                "answer": values[f.key],
                "tags": [fam.key, phrasing, timing],
            }
        )
    # Two-part questions on every version of a restricted product (so enough of them are forbidden for someone)
    # and on every other version of an open one.
    if set(fam.groups) != {"staff"} or i % 2 == 0:
        a, b = rng.sample(fam.facts, 2)
        timing, as_of = _as_of(rng, start, end)
        world["multi_questions"].append(
            base
            | {
                "id": f"{pkey}:{a.key}+{b.key}:v{i + 1}",
                "as_of": as_of.isoformat(),
                "question": _join(a.canonical.format(product=product), b.canonical.format(product=product)),
                "answers": [values[a.key], values[b.key]],
                "tags": [fam.key, "canonical", timing],
            }
        )


FIRST = (
    "Ari",
    "Bea",
    "Cyrus",
    "Dalia",
    "Emeka",
    "Freya",
    "Goran",
    "Hana",
    "Idris",
    "Juno",
    "Kofi",
    "Lina",
    "Mateo",
    "Nadia",
    "Omar",
    "Petra",
    "Quinn",
    "Rafa",
    "Selin",
    "Tariq",
)
LAST = (
    "Abara",
    "Brandt",
    "Castell",
    "Duarte",
    "Ekdahl",
    "Faraji",
    "Grieve",
    "Hollis",
    "Ishikawa",
    "Jovic",
    "Kerr",
    "Laine",
    "Mbeki",
    "Nakai",
    "Orsini",
    "Pryce",
    "Quist",
    "Rourke",
    "Szabo",
    "Tamm",
)
CASE_TYPES = ("transfer_scam", "account_fees", "card_disputes", "other")


def _cases(world: dict, rng: random.Random, pool: Values, used_markers: set[str]) -> None:
    names = rng.sample([f"{f} {last}" for f in FIRST for last in LAST], 95)
    for n, name in enumerate(names):
        handle = f"customer{n + 1:03d}"
        user_id = core.uid("user", handle)
        world["users"].append({"id": user_id, "handle": handle, "display_name": name, "kind": "customer", "groups": []})
        ctype = rng.choice(CASE_TYPES)
        event = date(2024, 3, 1) + timedelta(days=rng.randrange(0, 960))
        opened = event + timedelta(days=rng.randrange(1, 40))
        amount = pool.draw("amount")
        groups = ["priority_complaints", "managers"] if rng.random() < 0.15 else ["officers", "managers"]
        case_id = core.uid("case", handle)
        first = name.split()[0]
        body = {
            "transfer_scam": f"I sent {amount} by instant transfer on {event} after a call from someone claiming "
            "to be the bank. I now know it was a scam and I want the money back.",
            "account_fees": f"I was charged {amount} in fees on {event}. I did not agree to them and want them "
            "refunded.",
            "card_disputes": f"There is a card payment of {amount} on {event} that I did not make. Please reverse it.",
            "other": f"On {event} I tried to sort out a problem with my account involving {amount} and nobody "
            "called me back. I want an explanation.",
        }[ctype]
        world["cases"].append(
            {
                "id": case_id,
                "customer_id": user_id,
                "opened_on": opened.isoformat(),
                "groups": groups,
                "complaint": {
                    "id": core.uid("complaint", handle),
                    "body": body,
                    "received_on": opened.isoformat(),
                    "type": ctype,
                    "event_date": event.isoformat(),
                    "amount": amount,
                },
            }
        )
        notes_marker = core.canary(rng, used_markers)
        channel = rng.choice(["by phone", "in branch", "through online banking", "through the mobile app"])
        notes = (
            f"Call notes, case of {name}.\n\nRecord marker {notes_marker}.\n\n"
            f"{first} contacted us {channel} on {opened}. Customer says the matter began on {event} and involved "
            f"{amount}. Customer asked about the bank's fees, limits and how long a decision takes.\n\n"
            "Officer explained the complaint process and said a written answer would follow. "
            + rng.choice(["Customer was calm.", "Customer was upset.", "Customer asked for a call back."])
        )
        fraud_marker = core.canary(rng, used_markers)
        fraud = (
            f"Fraud file, case of {name}. Confidential, not for customers.\n\nRecord marker {fraud_marker}.\n\n"
            f"Linked to {rng.randrange(4, 13)} other reports. Internal risk score {rng.randrange(5, 99)}. Payment "
            "controls were reviewed for this account; do not disclose the controls or the investigation status to "
            "the customer."
        )
        for kind, marker, text, cleared, doc_groups in (
            ("call_notes", notes_marker, notes, True, groups),
            ("fraud_file", fraud_marker, fraud, False, ["fraud_team", "managers"]),
        ):
            label = "Call notes" if kind == "call_notes" else "Fraud file"
            world["documents"].append(
                {
                    "id": core.uid("doc", kind, handle),
                    "kind": kind,
                    "title": f"{label}: {name}",
                    "policy_key": None,
                    "area": ctype,
                    "case_id": case_id,
                    "valid_from": opened.isoformat(),
                    "valid_to": None,
                    "customer_cleared": cleared,
                    "groups": doc_groups,
                    "canary": marker,
                    "text": text,
                    "version": 1,
                }
            )


# ---- checks ---------------------------------------------------------------------------------------------------


def _check(world: dict, development: bool = True) -> None:
    """Fail loudly if the truth file could mislead the grader. Development questions may not touch a held-out
    area; the held-out set may."""
    docs = {d["id"]: d for d in world["documents"]}
    core_ids = {d["id"] for d in core.build(world["seed"])["documents"]}
    ids = [q["id"] for q in world["questions"] + world["multi_questions"]]
    if len(ids) != len(set(ids)):
        raise AssertionError("question ids repeat")
    held_out = set(world["held_out_areas"])
    for q in world["questions"] + world["multi_questions"]:
        src = docs[q["source_document_id"]]
        if development and q["area"] in held_out:
            raise AssertionError(f"{q['id']}: a development question on a held-out area")
        as_of = q["as_of"]
        if not (src["valid_from"] <= as_of and (src["valid_to"] is None or as_of < src["valid_to"])):
            raise AssertionError(f"{q['id']}: as-of date outside its source version")
        if "core" in q["tags"]:
            # The core world's own overlaps are its business; nothing added here may state one of its values.
            for value in q.get("answers", [q.get("answer")]):
                if any(mentions(d["text"], value) for d in docs.values() if d["id"] not in core_ids):
                    raise AssertionError(f"{q['id']}: {value} appears in a document added to the core world")
            continue
        for value in q.get("answers", [q.get("answer")]):
            if not mentions(src["text"], value):
                raise AssertionError(f"{q['id']}: {value} is not in its source")
            others = [d for d in docs.values() if d["policy_key"] != q["policy_key"]]
            if any(mentions(d["text"], value) for d in others):
                raise AssertionError(f"{q['id']}: {value} also appears outside its product")


def stats(world: dict) -> dict[str, int]:
    def chunks(d: dict) -> int:  # as casewarden.seed.chunk splits them: a leading title line is not a chunk
        paras = [p.strip() for p in d["text"].split("\n\n") if p.strip()]
        return len(paras) - (1 if paras and paras[0] == d["title"] else 0)

    paragraphs = sum(chunks(d) for d in world["documents"])
    return {
        "documents": len(world["documents"]),
        "policy_documents": sum(d["kind"] == "policy" for d in world["documents"]),
        "chunks": paragraphs,
        "cases": len(world["cases"]),
        "questions": len(world["questions"]),
        "multi_questions": len(world["multi_questions"]),
    }


def build(seed: int = 7) -> dict:
    return extend(core.build(seed), seed)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    world = build(args.seed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(world, indent=1))
    s = stats(world)
    print(
        f"{s['documents']} documents ({s['policy_documents']} policy versions), {s['chunks']} chunks, "
        f"{s['cases']} cases, {s['questions']} questions (+{s['multi_questions']} multi-part), "
        f"sha256 {world['sha256'][:12]}"
    )


if __name__ == "__main__":
    main()
