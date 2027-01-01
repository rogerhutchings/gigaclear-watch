"""Deterministic, scoped extraction from a verified archived response."""

import re
from dataclasses import dataclass, field

from bs4 import Comment, NavigableString, Tag

from ..parsing import STRUCTURAL_TAGS
from . import eligibility_rules as rules
from .eligibility_dates import body_dates, heading_dates
from .runner import _identity_key

EXTRACTOR_VERSION = "1.2.0"
HEADINGS = {f"h{rank}" for rank in range(1, 7)}
BLOCKS = STRUCTURAL_TAGS | {"div"}
IGNORE = {"script", "style", "template", "noscript", "nav", "footer"}
EDITION_CATEGORIES = {"residential_contract", "product_terms"}
DOCUMENT_CATEGORIES = EDITION_CATEGORIES | {
    "charges",
    "compensation",
    "advertising_evidence",
    "navigation",
}
TIER = re.compile(r"^The £[\d,]+ Gift Card is only available to\b", re.IGNORECASE)
VOUCHER_HEADING = re.compile(
    r"(?:gift card|voucher).*(?:terms|conditions)|^voucher$", re.IGNORECASE
)
VOUCHER_ROOT = re.compile(r"\b(?:gift card|voucher)\b", re.IGNORECASE)
RESTART = re.compile(
    r"(?:\S\s*1\.\s+|(?<=[a-z.]))(?=Advertised prices only)", re.IGNORECASE
)
ORDER_BY_EMAIL = re.compile(
    r"\bavailable for (?P<days>\d+) days from sending the email\b", re.IGNORECASE
)
PROMOTION_WIDE = re.compile(r"\bthis promotion is only available to\b", re.IGNORECASE)
BILL_CREDIT = re.compile(r"^Bill credit\s*\(", re.IGNORECASE)
WITNEY_WINNER = re.compile(
    r"\b(?:winner of the prize draw|winner that is not an existing)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Block:
    location: str
    tag: str
    text: str
    link_only: bool = False


@dataclass(frozen=True)
class Citation:
    evidence_key: str
    location: str
    excerpt: str
    start: int
    end: int


@dataclass
class Scope:
    scope_id: str
    parent_scope_id: str | None
    kind: str
    label: str
    anchor: Citation
    dates: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Condition:
    occurrence_id: str
    scope_id: str
    kind: str
    subject: str
    state: str
    value: dict | None
    citations: tuple[Citation, ...]
    semantic_key: str | None
    source_condition_id: str | None = None
    issue_id: str | None = None


@dataclass(frozen=True)
class Issue:
    issue_id: str
    scope_id: str
    code: str
    detail: str
    citations: tuple[Citation, ...]


@dataclass
class Extraction:
    scopes: list[Scope] = field(default_factory=list)
    conditions: list[Condition] = field(default_factory=list)
    timings: list[Condition] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def _blocks(main):
    """Keep inline text together and preserve headings, lists and paragraph order."""
    fragments = []
    parents = []
    count = 0

    def flush():
        nonlocal count
        text = " ".join("".join(value for value, _ in fragments).split())
        link_only = all(link for value, link in fragments if value.strip())
        fragments.clear()
        if text:
            count += 1
            element = parents[-1] if parents else main
            anchor = element.get("id")
            location = f"main/block[{count}]"
            if anchor:
                location += f"#{anchor}"
            return Block(location, element.name, text, link_only)
        return None

    def walk(node, in_link=False):
        if isinstance(node, NavigableString) and not isinstance(node, Comment):
            fragments.append((str(node), in_link))
        elif isinstance(node, Tag) and node.name not in IGNORE:
            boundary = node.name in BLOCKS
            if boundary:
                if block := flush():
                    yield block
                parents.append(node)
            for child in node.children:
                yield from walk(child, in_link or node.name == "a")
            if boundary:
                if block := flush():
                    yield block
                parents.pop()

    yield from walk(main)


class _Extraction:
    def __init__(self, body_key, evidence_key):
        self.body_key = body_key
        self.evidence_key = evidence_key
        self.result = Extraction()

    def cite(self, block, span=None):
        start, end = span if span is not None else (0, len(block.text))
        return Citation(
            self.evidence_key, block.location, block.text[start:end], start, end
        )

    def scope(self, kind, label, anchor, parent=None):
        parent_id = parent.scope_id if parent else None
        scope_id = _identity_key(
            "gigaclear-watch/eligibility-scope/v1",
            self.body_key,
            parent_id,
            kind,
            label,
            anchor.location,
            anchor.start,
        )
        scope = Scope(scope_id, parent_id, kind, label, anchor)
        self.result.scopes.append(scope)
        return scope

    def condition(
        self,
        scope,
        kind,
        subject,
        value,
        cite,
        *,
        state="explicit",
        source=None,
        issue=None,
        temporal=False,
        supporting=(),
    ):
        occurrence_id = _identity_key(
            "gigaclear-watch/eligibility-occurrence/v1",
            self.body_key,
            scope.scope_id,
            kind,
            subject,
            state,
            cite.location,
            cite.start,
            (value or {}).get("restriction"),
        )
        if value is not None:
            semantic_key = _identity_key(
                "gigaclear-watch/eligibility-meaning/v1",
                kind,
                subject,
                *(item for pair in sorted(value.items()) for item in pair),
            )
        else:
            semantic_key = None
        citations = (cite, *supporting, *(source.citations if source else ()))
        condition = Condition(
            occurrence_id,
            scope.scope_id,
            kind,
            subject,
            state,
            value,
            citations,
            semantic_key,
            source.occurrence_id if source else None,
            issue.issue_id if issue else None,
        )
        entries = self.result.timings if temporal else self.result.conditions
        entries.append(condition)
        return condition

    def issue(self, scope, code, detail, *citations):
        first = citations[0]
        issue_id = _identity_key(
            "gigaclear-watch/eligibility-issue/v1",
            scope.scope_id,
            code,
            first.location,
            first.start,
        )
        issue = Issue(issue_id, scope.scope_id, code, detail, citations)
        self.result.issues.append(issue)
        return issue

    def add_dates(self, scope, block, dates):
        for span, values in dates:
            citation = self.cite(block, span)
            scope.dates.append({**values, "citation": citation})
            if "ambiguous_hour" in (
                values.get("start_time_precision"),
                values.get("end_time_precision"),
            ):
                self.issue(
                    scope,
                    "unclear_campaign_clock_time",
                    "A stated boundary hour has no AM/PM or 24-hour clock equivalent.",
                    citation,
                )
            if (
                values["kind"] == "campaign_window"
                and values["start"]
                and values["end"]
                and values["start"] > values["end"]
            ):
                self.issue(
                    scope,
                    "inconsistent_campaign_window",
                    "The stated end precedes the stated start.",
                    citation,
                )


def _wait_value(match):
    return {
        "amount": int(match["amount"]),
        "unit": match["unit"].lower().removesuffix("s"),
        "comparator": rules.COMPARATORS[match["comparator"].lower()],
        "trigger": rules.TRIGGERS[match["trigger"].lower()],
        "prior_service": "gigaclear_residential_service",
        "previous_recipient": rules.RECIPIENTS[match["recipient"].lower()],
        "property_relation": rules.PROPERTY[match["property"].lower()],
        "evaluation_point": None,
        "day_count_convention": None,
    }


def _definition_terms(extraction, scope, blocks, index):
    """Accept a complete supported clause and cite other candidates for review."""
    block = blocks[index]
    text = block.text
    candidate = rules.DEFINITION.search(text) or rules.DEFINITION_HEADING.fullmatch(
        text
    )
    if candidate is None:
        return False
    start = candidate.start()
    prefix = re.split(r"[.!?]\s+", text[:start])[-1]
    context = text[: start - len(prefix)]
    statement = text[start:].removesuffix(".")
    intro = rules.DEFINITION_INTRO.match(statement)
    wait = rules.WAIT.fullmatch(statement[intro.end() :].strip()) if intro else None
    continuations = _definition_continuations(blocks, index)
    if (
        wait
        and prefix.strip().lower() in {"", "you"}
        and rules.DEFINITION_CONTEXT.fullmatch(context)
        and not continuations
    ):
        # Keep the reviewed clause's locator and original span.
        citation = extraction.cite(block, (start, start + len(statement)))
        extraction.condition(
            scope, "disconnection_wait", "applicant", _wait_value(wait), citation
        )
        return True

    citations = (
        extraction.cite(block),
        *(extraction.cite(following) for following in continuations),
    )
    if (
        not prefix
        and index
        and blocks[index - 1].tag not in HEADINGS
        and rules.DEFINITION_SPLIT_LEAD.search(blocks[index - 1].text)
    ):
        citations = (extraction.cite(blocks[index - 1]), *citations)
    issue = extraction.issue(
        scope,
        "unparsed_customer_definition",
        "The complete definition does not match a supported waiting clause.",
        *citations,
    )
    extraction.condition(
        scope,
        "disconnection_wait",
        "applicant",
        None,
        citations[0],
        state="ambiguous",
        issue=issue,
        supporting=citations[1:],
    )
    return False


def _definition_continuations(blocks, index):
    previous = blocks[index]
    continuation = []
    for following in blocks[index + 1 :]:
        text = following.text
        if (
            following.tag in HEADINGS
            or following.link_only
            or re.fullmatch(r"Reactivation(?: offer)?[:.]?", text, re.IGNORECASE)
        ):
            break
        connector = rules.DEFINITION_CONTINUATION.match(text)
        unfinished = (
            not previous.text.endswith((".", "!", "?"))
            and not re.match(r"^\d+[.)]\s", text)
            and not rules.DEFINITION.search(text)
        )
        if not (connector or unfinished):
            break
        continuation.append(following)
        previous = following
    return continuation


def _audience_terms(extraction, scope, block, role, *, credit, voucher, definition):
    text = block.text
    audience = rules.AUDIENCE.search(text)
    if (audience or credit or definition) and not rules.EXISTING.search(text):
        extraction.condition(
            scope,
            "customer_status",
            "applicant",
            {"status": "new"},
            extraction.cite(block),
        )
    if rules.NON_EXISTING.search(text):
        extraction.condition(
            scope,
            "customer_status",
            role,
            {"status": "non_existing"},
            extraction.cite(block),
        )
    if rules.EXISTING.search(text):
        status = (
            "within_minimum_term"
            if "within their minimum term" in text.lower()
            else "existing"
        )
        extraction.condition(
            scope, "customer_status", role, {"status": status}, extraction.cite(block)
        )
    if role == "referrer" and re.search(
        r"existing Gigaclear customer with a live service", text, re.IGNORECASE
    ):
        extraction.condition(
            scope,
            "service_status",
            role,
            {
                "live_service": True,
                "pre_order": "pre-order" in text,
                "open_order": "open Gigaclear order" in text,
                "relationship": "any_of",
            },
            extraction.cite(block),
        )
    if re.search(r"\bout of contract at point of recontract\b", text, re.IGNORECASE):
        extraction.condition(
            scope,
            "recontract_status",
            "existing_subscriber",
            {"status": "out_of_contract_at_recontract"},
            extraction.cite(block),
        )
    if role in {"referrer", "referred_applicant", "existing_subscriber"} and re.search(
        r"\b(?:UK resident aged 18 or over|resident in the UK and be 18 years or over)\b",
        text,
        re.IGNORECASE,
    ):
        extraction.condition(
            scope,
            "participant_requirement",
            role,
            {"residency": "UK", "minimum_age": 18},
            extraction.cite(block),
        )
    if re.search(
        r"publicly available to all new residential customers of the competitor",
        text,
        re.IGNORECASE,
    ):
        extraction.condition(
            scope,
            "customer_status",
            "competitor_customer",
            {"status": "new"},
            extraction.cite(block),
        )
    elif (
        voucher
        and not audience
        and not rules.DEFINITION.search(text)
        and re.search(r"\bby a new customer\b", text, re.IGNORECASE)
    ):
        # Qualification clauses also state the audience, but never add a second waiting definition.
        extraction.condition(
            scope,
            "customer_status",
            "applicant",
            {"status": "new"},
            extraction.cite(block),
        )


def _offer_terms(extraction, scope, block, *, reactivation_offer):
    text = block.text
    cite = extraction.cite(block)

    def add(kind, subject, **value):
        extraction.condition(scope, kind, subject, value, cite)

    preinstalled = rules.PREINSTALLED.search(text)
    if preinstalled:
        add("property_connection", "property", previous_gigaclear_installation=True)
    if rules.NO_PREVIOUS_CONNECTION.search(text):
        add("property_connection", "property", previous_gigaclear_connection=False)
    if re.search(
        r"free expert installation.*Smart WiFi nodes are purchased", text, re.IGNORECASE
    ):
        add(
            "offer_restriction",
            "order",
            restriction="smart_wifi_nodes_required_for_free_installation",
        )
    ready, preorder = rules.READY.search(text), rules.PREORDER.search(text)
    if ready or preorder:
        add(
            "property_serviceability",
            "property",
            ready_for_service=True if ready else None,
            selected_pre_order_area=True if preorder else None,
            relationship="any_of" if ready and preorder else "required",
        )
    if (preinstalled and reactivation_offer) or re.search(
        r"\beligible Gigaclear customers reactivating\b", text, re.IGNORECASE
    ):
        add("reactivation_status", "order", reactivation=True)
    elif re.search(
        r"\bare not reactivating a broadband service\b", text, re.IGNORECASE
    ):
        add("reactivation_status", "order", reactivation=False)
    if rules.POSTCODE_CHANNEL.search(text):
        add("sales_channel", "order", channel="eligible_postcode_online_or_phone")
    elif rules.CHANNEL.search(text):
        add("sales_channel", "order", channel="phone")
    elif affiliate := rules.AFFILIATE.search(text):
        add("sales_channel", "order", channel="affiliate", partners=affiliate[1])
    elif re.search(
        r"\bclaim to us at the time you are ordering.*\bcalling our telesales\b|\bprice match.*\bcontact the telesales team at the point of purchase\b",
        text,
        re.IGNORECASE,
    ):
        add("sales_channel", "claim", channel="phone_at_order")
    if re.search(r"\bcompetitor(?:’s|'s)?\b", text, re.IGNORECASE) and re.search(
        r"\bavailable (?:to (?:order|purchase)|for purchase)[^.!?]*(?:at your home|to your property|at the claimer[’']s address)",
        text,
        re.IGNORECASE,
    ):
        add(
            "competitor_serviceability",
            "property",
            available_from_competitor=True,
            evaluation_point="claim"
            if "at the time of your report" in text.lower()
            else None,
        )
    if re.search(
        r"\b(?:on (?:the )?date of purchase only|on the day of purchase)\b",
        text,
        re.IGNORECASE,
    ):
        add("offer_restriction", "claim", restriction="same_day_as_purchase")
    if match := rules.COMBINATIONS.search(text):
        add(
            "offer_restriction",
            "order",
            restriction="no_promotion_combination",
            exception="express_authorisation" if match["exception"] else None,
        )
    if match := rules.REDEMPTION.search(text):
        subject = "household" if "household" in match[0].lower() else "customer"
        add("redemption_limit", subject, limit=1)
    if match := rules.ALLOCATION.search(text):
        add("allocation_limit", "order", cap=int(match["cap"].replace(",", "")))
    elif "removed the allocation limit" in text.lower():
        add("allocation_limit", "order", cap=None, change_stated="removed")
    if rules.REFERRAL_EXCLUSION.search(text):
        for pattern, restriction in (
            (r"\bcannot refer themselves\b", "no_self_referral"),
            (r"\bIn Contract Offer\b", "excludes_in_contract_offer"),
            (
                r"\b6-month free introductory\b",
                "excludes_six_month_free_introductory_offer",
            ),
            (r"\bor a free introductory offer\b", "excludes_free_introductory_offer"),
        ):
            if re.search(pattern, text, re.IGNORECASE):
                add("offer_restriction", "referral", restriction=restriction)
    for match in rules.MINIMUM_TERM.finditer(text):
        if "revert" not in text.lower() and scope.kind != "document":
            extraction.condition(
                scope,
                "minimum_contract_term",
                "order",
                {"amount": int(match["amount"] or match["reverse"]), "unit": "month"},
                extraction.cite(block, match.span()),
            )
    if "order by using the link/code" in text.lower():
        add("sales_channel", "order", channel="club_link_or_code")
    elif re.search(r"\bmust follow the Referral link\b", text, re.IGNORECASE):
        add("sales_channel", "referred_applicant", channel="referral_link")
    elif re.search(
        r"\bbefore placing an order.*same email address\b", text, re.IGNORECASE
    ):
        add(
            "offer_restriction",
            "referred_applicant",
            restriction="preregister_with_order_email",
        )


def _timing(extraction, scope, block):
    text = block.text
    cite = extraction.cite(block)

    def timing(kind, amount, unit, trigger, comparator=None):
        extraction.condition(
            scope,
            kind,
            "order"
            if kind
            in {"order_window", "switching_proof_deadline", "activation_lead_time"}
            else "customer",
            {
                "amount": int(amount) if amount.isdecimal() else 1,
                "unit": unit,
                "trigger": trigger,
                "comparator": comparator,
            },
            cite,
            temporal=True,
        )

    # Monthly price guarantees can use the words promotional period but have no order window.
    if match := rules.WINDOW_DURATION.search(text):
        if "information correct date" in text.lower():
            timing("order_window", match[1], "day", "direct_mail_information_date")
        elif "notified by email your service is live" in text.lower():
            timing("order_window", match[1], "day", "live_service_notification_email")
    if match := ORDER_BY_EMAIL.search(text):
        timing("order_window", match["days"], "day", "offer_email_sent")
    if match := rules.LEAD.search(text):
        timing(
            "activation_lead_time",
            match[1],
            "day",
            "reactivation_processing",
            "possible_minimum",
        )
    if match := rules.PROOF.search(text):
        trigger = (
            "order_confirmation_date"
            if "of the date" in match[0]
            else "order_confirmation_received"
        )
        timing("switching_proof_deadline", match[1], "day", trigger, "lte")
    if match := rules.CLUB_REWARD.search(text):
        timing(
            "reward_fulfilment", match[1], "day", "customer_service_connected_and_live"
        )
    if match := rules.NOTICE.search(text):
        # Preserve the actual clock unit and excerpt. Notice is never a disconnection wait.
        timing(
            "notice_period",
            match[1],
            match[2].lower().removesuffix("s"),
            "notice_given",
        )
    for kind, pattern in rules.REWARD_TIMES:
        if not (match := re.search(pattern, text, re.IGNORECASE)):
            continue
        if kind == "reward_claim_deadline":
            timing(kind, match["amount"], "day", "reward_email", "lte")
        elif kind == "reward_retention":
            renewal = match.groupdict().get("renewal")
            timing(
                kind,
                renewal or match["amount"],
                "day",
                "renewal_activation" if renewal else "activation",
            )
        elif "Gift Card" in text or "by email" in match[0]:
            if "gone live" in text or "goes live" in text.lower():
                trigger = "referred_service_live"
            elif "eligibility requirements" in text:
                trigger = "referenced_reward_requirements_met"
            elif "renewal activation" in text:
                trigger = "renewal_activation"
            elif "activation" in text:
                trigger = "activation"
            else:
                continue
            timing(
                kind,
                match["amount"] or match["elapsed"],
                "day",
                trigger,
                "lte" if "within" in match[0] else None,
            )
    if re.search(
        r"\b(?:up to|less than|between 1 and) 12 months (?:remaining|left)\b",
        text,
        re.IGNORECASE,
    ):
        match = re.search(
            r"(up to|less than|between 1 and) 12 months", text, re.IGNORECASE
        )
        endpoint = {"up to": "lte", "less than": "lt", "between 1 and": None}[
            match[1].lower()
        ]
        extraction.condition(
            scope,
            "switching_contract_remaining",
            "applicant",
            {
                "maximum": 12,
                "minimum": 1 if "between" in match[1].lower() else None,
                "unit": "month",
                "maximum_comparator": endpoint,
                "provider": "existing_other_provider",
            },
            cite,
        )


def _resolve_waits(extraction, *, voucher_scopes, reactivation_scopes, credit_scopes):
    result = extraction.result
    conditions_by_scope = {}
    for condition in result.conditions:
        conditions_by_scope.setdefault(condition.scope_id, []).append(condition)
    scope_by_id = {scope.scope_id: scope for scope in result.scopes}

    for scope in result.scopes:
        local = conditions_by_scope.get(scope.scope_id, [])
        waits = [c for c in local if c.kind == "disconnection_wait"]
        direct = [c for c in waits if c.state == "explicit"]
        if len({condition.semantic_key for condition in direct}) > 1:
            extraction.issue(
                scope,
                "conflicting_disconnection_waits",
                "The same scope states different disconnection conditions.",
                *(condition.citations[0] for condition in direct),
            )
        parent_conditions = conditions_by_scope.get(scope.parent_scope_id, [])
        shared = [
            c
            for c in parent_conditions
            if c.kind == "customer_status"
            and c.subject == "applicant"
            and c.value["status"] == "new"
            and PROMOTION_WIDE.search(c.citations[0].excerpt)
        ]
        if (
            scope.kind == "benefit"
            and scope.parent_scope_id in voucher_scopes
            and TIER.search(scope.anchor.excerpt)
            and shared
        ):
            # A named tier is part of the voucher value clause. The shared audience
            # refers expressly to this Promotion rather than to an adjacent offer.
            audience = shared[0]
            extraction.condition(
                scope,
                "customer_status",
                "applicant",
                audience.value,
                scope.anchor,
                state="inherited",
                source=audience,
            )
            sources = [c for c in parent_conditions if c.kind == "disconnection_wait"]
            if (
                not waits
                and len({c.semantic_key for c in sources}) == 1
                and sources[0].state == "explicit"
            ):
                extraction.condition(
                    scope,
                    "disconnection_wait",
                    "applicant",
                    sources[0].value,
                    scope.anchor,
                    state="inherited",
                    source=sources[0],
                )
            elif not waits:
                if sources:
                    issue = extraction.issue(
                        scope,
                        "unresolved_shared_wait",
                        "The shared voucher does not establish one determinable disconnection condition.",
                        scope.anchor,
                        *(c.citations[0] for c in sources),
                    )
                    extraction.condition(
                        scope,
                        "disconnection_wait",
                        "applicant",
                        None,
                        scope.anchor,
                        state="ambiguous",
                        issue=issue,
                    )
                else:
                    extraction.condition(
                        scope,
                        "disconnection_wait",
                        "applicant",
                        None,
                        scope.anchor,
                        state="unspecified",
                        source=audience,
                    )
            continue

        statuses = [
            c
            for c in local
            if c.kind == "customer_status"
            and c.subject in {"applicant", "referred_applicant"}
            and c.value["status"] in {"new", "non_existing"}
        ]
        if any(
            c.kind == "reactivation_status" and c.value["reactivation"] for c in local
        ) and not any(c.kind == "sales_channel" for c in local):
            extraction.condition(
                scope,
                "sales_channel",
                "order",
                None,
                scope.anchor,
                state="unspecified",
            )
        if not statuses or waits:
            continue
        audience = statuses[0]
        if scope.scope_id in reactivation_scopes | credit_scopes:
            # A visible general definition is a candidate, not an automatic default.
            candidates = [
                c
                for c in result.conditions
                if c.kind == "disconnection_wait"
                and c.state == "explicit"
                and scope_by_id[c.scope_id].parent_scope_id == scope.parent_scope_id
                and c.scope_id not in voucher_scopes
                and c.scope_id not in reactivation_scopes
            ]
            if candidates:
                source = candidates[0] if len(candidates) == 1 else None
                issue = extraction.issue(
                    scope,
                    "possible_inheritance",
                    "The separately stated offer uses the general customer term without explicitly adopting its definition.",
                    scope.anchor,
                    *(c.citations[0] for c in candidates),
                )
                extraction.condition(
                    scope,
                    "disconnection_wait",
                    audience.subject,
                    None,
                    audience.citations[0],
                    state="ambiguous",
                    source=source,
                    issue=issue,
                )
                continue
        extraction.condition(
            scope,
            "disconnection_wait",
            audience.subject,
            None,
            audience.citations[0],
            state="unspecified",
        )


def extract_eligibility(tree, *, body_key, evidence_key, title, category):
    """Extract from one parsed HTML representation using stable body and evidence IDs."""
    blocks = list(_blocks(tree.main))
    extraction = _Extraction(body_key, evidence_key)
    title_block = Block("title", "title", title)
    heading = next((block for block in blocks if block.tag == "h1"), title_block)
    document = extraction.scope("document", heading.text, extraction.cite(heading))
    campaign = document
    if category not in DOCUMENT_CATEGORIES:
        campaign = extraction.scope(
            "campaign", heading.text, extraction.cite(heading), document
        )
    edition = category in EDITION_CATEGORIES
    periods = list(
        heading_dates(
            heading.text,
            edition=edition,
            basis="title" if heading == title_block else "heading",
        )
    )
    header = heading
    if not periods and heading != title_block:
        periods = list(heading_dates(title, edition=edition, basis="title"))
        header = title_block
    extraction.add_dates(campaign, header, periods)
    date_hint = periods[0][1]["start"] if periods and not edition else None

    section = campaign
    role = "applicant"
    voucher_scopes = (
        {campaign.scope_id}
        if category == "voucher" or VOUCHER_ROOT.search(heading.text)
        else set()
    )
    reactivation_scopes = set()
    credit_scopes = set()
    heading_stack = []
    for index, block in enumerate(blocks):
        if block is heading or block.link_only:
            continue
        text = block.text
        is_reactivation = re.fullmatch(
            r"Reactivation(?: offer)?[:.]?", text, re.IGNORECASE
        )
        if block.tag in HEADINGS or is_reactivation:
            rank = int(block.tag[1]) if block.tag in HEADINGS else 2
            while heading_stack and heading_stack[-1][0] >= rank:
                heading_stack.pop()
            parent = (
                heading_stack[-1][1]
                if heading_stack
                else (
                    document
                    if campaign != document
                    and (VOUCHER_HEADING.search(text) or is_reactivation)
                    else campaign
                )
            )
            section = extraction.scope("section", text, extraction.cite(block), parent)
            heading_stack.append((rank, section))
            role = "applicant"
            if is_reactivation:
                reactivation_scopes.add(section.scope_id)
            if VOUCHER_HEADING.search(text):
                voucher_scopes.add(section.scope_id)
            extraction.add_dates(section, block, heading_dates(text, edition=edition))
            if rules.DEFINITION_HEADING.fullmatch(text) and not (
                index + 1 < len(blocks)
                and rules.DEFINITION.search(blocks[index + 1].text)
            ):
                _definition_terms(extraction, section, blocks, index)
            continue

        if (joined := RESTART.search(text)) and section == campaign:
            citation = extraction.cite(block, (joined.end(), len(text)))
            section = extraction.scope(
                "section", "Restarted offer terms", citation, campaign
            )
            extraction.issue(
                section,
                "unclear_section_boundary",
                "A pricing clause starts inside another clause. Its separate offer scope is uncertain.",
                extraction.cite(block),
            )
        if rules.REFERRER.search(text):
            role = "referrer"
            section = extraction.scope(
                "section", "Referrer", extraction.cite(block), campaign
            )
        elif REFERRED_START.search(text):
            role = "referred_applicant"
            section = extraction.scope(
                "section", "Referred applicant", extraction.cite(block), campaign
            )
        if role != "applicant" and BOTH_PARTIES.search(text):
            role, section = "applicant", campaign
        if BILL_CREDIT.search(text):
            section = extraction.scope(
                "section", "Bill credit", extraction.cite(block), document
            )
            credit_scopes.add(section.scope_id)
        elif section.scope_id in credit_scopes and not re.search(
            r"\b(?:proof|bill credit|existing contract)\b", text, re.IGNORECASE
        ):
            section = campaign

        scope = section
        voucher = section.scope_id in voucher_scopes
        if voucher and TIER.search(text):
            scope = extraction.scope(
                "benefit",
                re.match(r"^The £[\d,]+ Gift Card", text)[0],
                extraction.cite(block),
                section,
            )
        elif (
            rules.NO_PREVIOUS_CONNECTION.search(text)
            and "free expert installation" in text.lower()
        ):
            scope = extraction.scope(
                "benefit", "Free expert installation", extraction.cite(block), section
            )
        elif re.search(
            r"\bpackage\b.*\bonly available .*place an order before",
            text,
            re.IGNORECASE,
        ):
            scope = extraction.scope(
                "benefit",
                "Package-specific order deadline",
                extraction.cite(block),
                section,
            )
        elif WITNEY_WINNER.search(text):
            label = (
                "Prize for non-existing customers"
                if rules.NON_EXISTING.search(text)
                else "Prize for existing customers"
            )
            scope = extraction.scope("benefit", label, extraction.cite(block), section)

        claim_role = role
        if role == "applicant" and (
            rules.EXISTING.search(text) or category == "recontract"
        ):
            claim_role = "existing_subscriber"
        _audience_terms(
            extraction,
            scope,
            block,
            claim_role,
            credit=bool(BILL_CREDIT.search(text)),
            voucher=voucher,
            definition=_definition_terms(extraction, scope, blocks, index),
        )
        _offer_terms(
            extraction,
            scope,
            block,
            reactivation_offer=category == "reactivation"
            or section.scope_id in reactivation_scopes
            or "property reactivation offer" in heading.text.lower(),
        )
        _timing(extraction, scope, block)
        extraction.add_dates(scope, block, body_dates(text, date_hint))
        if edition and re.fullmatch(r"[A-Za-z]+ 20\d{2}", text):
            extraction.add_dates(
                scope,
                block,
                heading_dates(text, edition=True, basis="edition statement"),
            )

    if any("removed the allocation limit" in block.text.lower() for block in blocks):
        removal = next(
            block
            for block in blocks
            if "removed the allocation limit" in block.text.lower()
        )
        earlier = next(
            (
                block
                for block in blocks
                if re.search(
                    r"first [\d,]+ eligible customers only", block.text, re.IGNORECASE
                )
            ),
            None,
        )
        if earlier:
            extraction.issue(
                campaign,
                "conflicting_allocation_wording",
                "The retained page describes both an allocation cap and its removal.",
                extraction.cite(earlier),
                extraction.cite(removal),
            )
    for scope in extraction.result.scopes:
        if scope.scope_id not in voucher_scopes:
            continue
        local_timings = [
            item
            for item in extraction.result.timings
            if item.scope_id == scope.scope_id
        ]
        for timing in local_timings:
            if (
                timing.kind == "reward_fulfilment"
                and timing.value["trigger"] == "referenced_reward_requirements_met"
            ):
                citation = timing.citations[0]
                if re.search(r"\bclauses? 7 and 8\b", citation.excerpt, re.IGNORECASE):
                    following = blocks[
                        next(
                            i
                            for i, block in enumerate(blocks)
                            if block.location == citation.location
                        )
                        + 1 :
                    ]
                    if not re.match(r"7[.)] ", following[0].text if following else ""):
                        extraction.issue(
                            scope,
                            "unresolved_reward_reference",
                            "Reward issue refers to numbered requirements that are not labelled in the surrounding voucher text.",
                            citation,
                        )
    switch = [
        condition
        for condition in extraction.result.conditions
        if condition.kind == "switching_contract_remaining"
    ]
    if len({condition.semantic_key for condition in switch}) > 1:
        extraction.issue(
            campaign,
            "conflicting_switching_threshold",
            "This response uses different bounds for the remaining term with the other provider.",
            *(condition.citations[0] for condition in switch),
        )
    _resolve_waits(
        extraction,
        voucher_scopes=voucher_scopes,
        reactivation_scopes=reactivation_scopes,
        credit_scopes=credit_scopes,
    )
    return extraction.result


REFERRED_START = re.compile(r"\bto be eligible to accept a referral\b", re.IGNORECASE)
BOTH_PARTIES = re.compile(r"\bboth (?:the )?referrer and\b", re.IGNORECASE)
