"""Clause patterns for the archived residential offer families."""

import re

NEW = r"new (?:Gigaclear |residential )*(?:broadband )?customers?"
COMPARATORS = {
    "at least": "gte",
    "no fewer than": "gte",
    "more than": "gt",
    "over": "gt",
    "less than": "lt",
    "at most": "lte",
    "up to": "lte",
}
RECIPIENTS = {
    "you": "applicant",
    "you alone": "applicant",
    "any member of your household": "household_member",
    "you or any member of your household": "applicant_or_household_member",
}
TRIGGERS = {
    "were disconnected": "prior_service_disconnected",
    "were cancelled": "prior_service_cancelled",
    "expired": "prior_service_expired",
    "ended": "prior_service_ended",
}
PROPERTY = {
    "the relevant property": "same_relevant_property",
    "the property you are ordering for": "same_relevant_property",
    "a previous property": "previous_property",
    "any property": "any_property",
}

# Candidate detection is wider than the wording eligible for normalisation.
DEFINITION_INTRO = re.compile(
    r"""(?:qualify as (?:a )?["“']?new customer["”']? (?:if|when)|"""
    r"""["“']?new customer["”']? (?:means|is defined as))\b""",
    re.IGNORECASE,
)
DEFINITION = re.compile(
    rf"""\b(?:qualif(?:y|ies)|counts?|eligib(?:le|ility)|classif(?:y|ies)"""
    rf"""|treat(?:ed)?|regard(?:ed)?|class(?:ed)?|consider(?:ed)?|recognis(?:e|ed)|"""
    rf"""seen|viewed|deemed|defin(?:e|es|ed)) (?:as |to be )?(?:a )?["“‘']?{NEW}\b|"""
    rf"""(?<!\w)["“‘']?{NEW}["”’']?(?: (?:means?|is|are|includes?|refers? to|must|"""
    r"""only if|if|when|status|definition)\b|\s*:)""",
    re.IGNORECASE,
)
DEFINITION_CONTINUATION = re.compile(
    r"^(?:\d+[.)]\s*)?(?:and|or|but|except|unless|provided|subject to|otherwise|"
    r"alternatively|however|in addition|additionally|also|only if|"
    r"(?:you|applicants?|customers?|your household) (?:must(?: also)?|"
    r"(?:can|may) also qualify|also (?:must|need to))|"
    r"(?:this|the) (?:definition|requirement|waiting period|exception)|"
    r"(?:an? )?exception(?:s)?(?: to this)?)\b",
    re.IGNORECASE,
)
DEFINITION_CONTEXT = re.compile(
    r"\s*(?:\d+[.)]\s*)?(?:This Promotion is only available to new residential customers "
    r"who place a qualifying order during the Promotion Period\.\s*)?",
    re.IGNORECASE,
)
DEFINITION_HEADING = re.compile(
    rf"(?:definition of (?:a )?{NEW}|{NEW} definition)[:.]?",
    re.IGNORECASE,
)
DEFINITION_SPLIT_LEAD = re.compile(
    r"\b(?:qualif(?:y|ies)|counts?|treated|regarded|classed|considered|eligible) as(?: a)?$",
    re.IGNORECASE,
)
WAIT = re.compile(
    rf"(?P<comparator>{'|'.join(COMPARATORS)}) (?P<amount>\d+) "
    r"(?P<unit>days?|weeks?|months?|years?) (?:have|has) passed since "
    rf"(?:the )?services? at (?P<property>{'|'.join(PROPERTY)})[\s,–—-]+"
    rf"previously received by (?P<recipient>{'|'.join(RECIPIENTS)})[\s,–—-]+"
    rf"(?P<trigger>{'|'.join(TRIGGERS)})\b",
    re.IGNORECASE,
)
AUDIENCE = re.compile(
    rf"\b(?:only (?:applicable|apply|applies|available) to|"
    rf"(?:is )?(?:open |available )to|\bbetween \d+ and \d+ months remaining for) {NEW}\b",
    re.IGNORECASE,
)
NON_EXISTING = re.compile(
    r"\bnot be an existing Gigaclear customer\b|\bis not an existing Gigaclear Customer\b",
    re.IGNORECASE,
)
EXISTING = re.compile(
    r"\b(?:only available to existing customers who are eligible to recontract|"
    r"existing Gigaclear customers? (?:who (?:are )?)?currently within their minimum term|"
    r"an existing Gigaclear customer (?:with a live service|and the winner))\b",
    re.IGNORECASE,
)
REFERRED = re.compile(r"\b(?:Referee|Friend) must\b", re.IGNORECASE)
REFERRER = re.compile(r"\bto be eligible to refer a friend\b", re.IGNORECASE)

COMBINATIONS = re.compile(
    r"\b(?:offer[s]?|this promotion) cannot be used in conjunction with any other promotional offer"
    r"(?P<exception> unless expressly stated by Gigaclear)?",
    re.IGNORECASE,
)
REDEMPTION = re.compile(
    r"\b(?:limited to|only) one Gift Card (?:will be delivered )?per customer|"
    r"\b(?:one per|once per) (?:winning )?household",
    re.IGNORECASE,
)
PREINSTALLED = re.compile(
    r"\bconnection point that has previously been installed with a Gigaclear connection\b",
    re.IGNORECASE,
)
NO_PREVIOUS_CONNECTION = re.compile(
    r"\bproperties not previously connected to Gigaclear\b", re.IGNORECASE
)
READY = re.compile(
    r"\bready[- ]for[- ]service connection point\b|"
    r"\bconnection point is ready for service\b",
    re.IGNORECASE,
)
PREORDER = re.compile(r"\b(?:selected )?pre[- ]order build areas?\b", re.IGNORECASE)
CHANNEL = re.compile(
    r"\b(?:only (?:available|applicable) (?:when you order )?by (?:calling|telephone)|"
    r"only available (?:when you order )?over the phone|"
    r"only available on orders placed by telephone|phone-only offer|"
    r"orders? by phone|place their order by telephone|call(?:ing)? (?:our )?(?:sales|telesales))\b",
    re.IGNORECASE,
)
POSTCODE_CHANNEL = re.compile(
    r"\benter an eligible postcode on gigaclear\.com or place an order by calling\b",
    re.IGNORECASE,
)
AFFILIATE = re.compile(
    r"\bvia the (MSM or Uswitch) affiliate websites\b", re.IGNORECASE
)
MINIMUM_TERM = re.compile(
    r"\b(?:minimum |new )?(?P<amount>\d+)[- ]month (?:minimum (?:term|commitment)|"
    r"contract applies|contracts\b)|\bminimum (?:term|commitment) of (?P<reverse>\d+) months",
    re.IGNORECASE,
)
WINDOW_DURATION = re.compile(r"\b(\d+)[- ]day promotional period\b", re.IGNORECASE)
REFERRAL_EXCLUSION = re.compile(
    r"\b(?:promotion will not apply where|cannot refer themselves)\b",
    re.IGNORECASE,
)
PROOF = re.compile(
    r"\bwithin (?:(?:seven|two) \()?\b(\d+)\)? days? "
    r"(?:from the date you receive|of receiving|of the date of) (?:your )?order confirmation\b",
    re.IGNORECASE,
)
LEAD = re.compile(
    r"\breactivation may be available from as little as (\d+) days\b", re.IGNORECASE
)
NOTICE = re.compile(
    r"\b(?:at least )?(\d+|one) (?:calendar )?(days?|months?)[’']? (?:written )?notice\b",
    re.IGNORECASE,
)
REWARD_TIMES = (
    (
        "reward_retention",
        (
            r"(?:remain actively connected for (?P<amount>\d+) days|"
            r"(?:cancel|downgrade)[^.!?]+within (?P<renewal>\d+) days of renewal activation)"
        ),
    ),
    (
        "reward_fulfilment",
        (
            r"(?:issued (?:by email )?(?:within |after )?|by email )"
            r"(?P<amount>\d+) days|issued by email after (?P<elapsed>\d+) days"
        ),
    ),
    (
        "reward_claim_deadline",
        r"claim (?:the |their )?Gift Card within (?P<amount>\d+) days",
    ),
)

ALLOCATION = re.compile(
    r"\bfirst (?P<cap>[\d,]+) (?:eligible customers only|customers who place an order)\b",
    re.IGNORECASE,
)
CLUB_REWARD = re.compile(
    r"\bwill receive the Reward after your Gigaclear service has been connected and live for (\d+) days\b",
    re.IGNORECASE,
)
