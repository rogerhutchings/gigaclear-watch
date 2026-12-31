"""Deterministic rules for verified content versions."""

import re
from dataclasses import dataclass
from xml.etree.ElementTree import Element

RULESET_VERSION = "1.1.0"

CATEGORIES = {
    "discovery": "Discovery source",
    "navigation": "Document navigation",
    "residential_contract": "Residential contract",
    "product_terms": "Product terms",
    "monthly_campaign": "Monthly campaign",
    "targeted_promotion": "Targeted promotion",
    "price_match": "Price match",
    "flash_sale": "Flash sale",
    "voucher": "Voucher promotion",
    "reactivation": "Reactivation offer",
    "referral": "Referral scheme",
    "recontract": "Recontract offer",
    "switching": "Switching offer",
    "charges": "Charges guide",
    "compensation": "Compensation scheme",
    "community": "Community scheme or event",
    "advertising_evidence": "Advertising evidence",
    "unknown": "Unknown",
}

LABELS = {
    "reactivation": "Reactivation material",
    "new_customer": "New customer wording",
    "existing_customer": "Existing customer wording",
    "gift_card": "Gift card or retail voucher",
    "free_months": "Free broadband months",
    "telephone_sales": "Telephone ordering",
    "postcode_pricing": "Postcode based offers or pricing",
    "previously_connected_property": "Previously connected property",
    "affiliate": "Affiliate channel",
    "switching_credit": "Switching credit",
    "early_termination": "Early termination charges",
    "eligibility_definition": "Explicit new customer definition",
    "black_friday": "Explicit Black Friday wording",
}


@dataclass(frozen=True)
class Signal:
    location: str
    excerpt: str


@dataclass(frozen=True)
class Match:
    label: str
    rule: str
    signals: tuple[Signal, ...]


@dataclass(frozen=True)
class Classification:
    primary: Match
    secondary: tuple[Match, ...] = ()
    competing: tuple[Match, ...] = ()
    issue: str | None = None


def _clean(text):
    return " ".join(text.split())


def _find(pattern, sources, *, context=False):
    for source in sources:
        if match := re.search(pattern, source.excerpt, re.IGNORECASE):
            if not context and len(source.excerpt) <= 200:
                return source
            start = max(0, match.start() - 35)
            end = min(len(source.excerpt), start + max(145, match.end() - start + 20))
            return Signal(
                source.location,
                ("…" if start else "")
                + source.excerpt[start:end]
                + ("…" if end < len(source.excerpt) else ""),
            )
    return None


def _main_text(main):
    parts = []
    for node in main.strings:
        if not node.strip():
            continue
        if node.parent.name == "a" or node.parent.find_parent("a"):
            if not parts or parts[-1] != "[…]":
                parts.append("[…]")
        else:
            parts.append(str(node))
    return _clean(" ".join(parts))


MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
MONTHLY = (
    rf"^(?:(?:terms (?:and|&) conditions|promotion terms)[:\s–-]+)?"
    rf"{MONTH}(?:\s*(?:&|and|/|–|-)\s*{MONTH})?\s+20\d{{2}}"
    r"(?:\s+(?:promotion|campaign|offer))?(?:\s+(?:terms(?: (?:and|&) conditions)?|t&cs))?"
    r"(?:\s*\|\s*Gigaclear)?$"
)
NEW_CUSTOMER = r"\bnew (?:Gigaclear |residential )*customers?\b"
OFFER_AUDIENCE = NEW_CUSTOMER + r"|qualifying orders?\b"
OFFER_TERMS = (
    r"promotional period|promotion period|advertised (?:promotional )?prices"
    r"|offer (?:is |will be )?(?:only )?available|offer code"
)
OFFER = (OFFER_AUDIENCE, OFFER_TERMS)
GIFT = r"\bgift cards?\b|\bAmazon(?:\.co\.uk)? vouchers?\b"
PROPERTY = (
    r"properties?[^.!?]{0,100}(?:previously (?:been )?(?:installed|connected)|"
    r"previously had (?:a )?(?:Gigaclear|broadband|full fibre))"
    r"|previously (?:Gigaclear[- ]?)?connected propert(?:y|ies)"
    r"|connection point that has previously been installed"
)
REACTIVATION = (
    r"\breactivation\s*(?:offer\b|terms\b|[:.]|\d+\.)"
    r"|service reactivation\b|reactivat(?:e|ing) (?:an? )?(?:Gigaclear |residential )*"
    r"(?:broadband |full fibre )?service\b"
)
PRODUCT = (
    r"\b(?:smart wi-?fi|eero (?:secure|plus)|home phone|static ip|router rental)\b"
)
CONTRACT = (
    r"terms and conditions on which we supply",
    r"order confirmation",
    r"our contract|end (?:this|the|your) contract|terminate (?:this|the|your) contract",
)
SWITCH = r"(?:current|existing|another|other) (?:broadband |internet )?(?:contract|provider)|contract (?:ends|end date)"
CREDIT = r"(?:bill|account|switching) credit"
PREVIOUS_CONTRACT_END = (
    r"(?:(?:current|existing|previous|other|old) "
    r"(?:(?:ISP|(?:internet |broadband )?(?:service )?provider)[’']s )?"
    r"(?:broadband |internet )?contract (?:end date|ends|expires))"
)
SWITCHING_CREDIT = (
    r"\b(?:bill|switching) credit\b"
    r"(?:\W{0,8}(?:is |will be )?(?:only )?(?:available to|for|applies to)\b"
    r"|.{0,75}[.!?] (?:to qualify|to be eligible)\b)"
    r".{0,105}(?:remaining|left) on (?:their |your |an? )?"
    r"(?:(?:current|existing|previous) (?:broadband |internet )?contract|"
    r"(?:broadband |internet )?contract with (?:their |your |an? )?(?:current|existing|previous) (?:provider|ISP))"
    r"|\b(?:(?:monthly (?:broadband )?price|broadband (?:price|charges?))"
    r"[^.!?]{0,65}(?:set to|reduced to|will be|is) (?:zero|£\s*0\b)"
    r"|free (?:Gigaclear )?(?:full fibre|(?:residential )?broadband))"
    r"[^;.!?]{0,85}(?:until|up to|through to) (?:your |the |their )?"
    + PREVIOUS_CONTRACT_END
)
TERMINATION = r"early termination (?:charges?|fees?)"

# Within each tier, different categories are equally strong. A dedicated subject
# outranks a general date or offer format. Supplemental material supplies labels.
PRIMARY_TIERS = (
    (
        (
            "residential_contract",
            "residential-supply-agreement",
            r"residential.*terms",
            CONTRACT,
        ),
        (
            "product_terms",
            "separate-product-agreement",
            PRODUCT,
            (
                (
                    r"terms and conditions apply in addition|about .{0,30}(?:service|equipment)|"
                    r"(?:these|separate) terms (?:apply|govern)"
                ),
                PRODUCT,
            ),
        ),
        (
            "charges",
            "charges-and-calculation",
            r"charges guide|early termination charges",
            (
                r"when it applies|how do we calculate|how much|charges that may apply|calculate[^.]{0,65}charge",
            ),
        ),
        (
            "compensation",
            "compensation-scheme",
            r"compensation(?: scheme)?",
            (
                r"delay|miss(?:ed)? (?:an? )?(?:installation |engineer )?appointment",
                CREDIT + r"|Ofcom requirements",
            ),
        ),
        (
            "community",
            "community-fund-or-event",
            r"sports club fund|quiz event|community (?:fund|grant|event)",
            (r"(?:sports )?equipment reward|winning team|prize|grant award",),
        ),
        (
            "advertising_evidence",
            "advertising-claims-methodology",
            r"verification|advertis(?:ing|ement) (?:claims|evidence)|speed claims",
            (
                r"average broadband speed|median average|speed comparison",
                r"Ofcom|comparison:|at least 50% of users",
            ),
        ),
        (
            "price_match",
            "competitor-price-match-claim",
            r"\bprice[ -]match\b",
            (
                r"competitors?",
                r"lower price|cheaper|match their price",
                r"claim|we will match",
            ),
        ),
        ("flash_sale", "named-flash-sale", r"\bflash sale\b", OFFER),
        (
            "reactivation",
            "dedicated-reactivation-offer",
            r"\breactivation\b",
            (PROPERTY + r"|" + REACTIVATION, OFFER_AUDIENCE),
        ),
        (
            "referral",
            "referral-participation",
            r"refer[- ]a[- ]friend|referral (?:scheme|promotion)",
            (
                r"referrer|referred (?:customer|friend)",
                r"referral link|share (?:their|your)",
            ),
        ),
        (
            "recontract",
            "recontract-participation",
            r"recontract|renewal (?:offer|promotion)",
            (
                r"eligible to recontract|renewal activation|renew (?:their|your) (?:contract|agreement)|out of contract",
            ),
        ),
        (
            "switching",
            "switch-while-in-contract",
            r"in[- ]contract offer|switch (?:to|early)|in contract elsewhere",
            (SWITCH, r"switch to|proof of|place their order|keep paying|" + CREDIT),
        ),
    ),
    (
        (
            "voucher",
            "dedicated-voucher-terms",
            r"voucher (?:promotion|terms)|gift card (?:promotion|offer|terms)|bonus voucher",
            (GIFT, r"will (?:receive|be issued)|(?:redeem|claim) (?:the|your)"),
        ),
    ),
    (
        (
            "targeted_promotion",
            "explicit-exclusive-or-targeted-offer",
            (
                rf"\b(?:exclusive|targeted) (?:broadband )?(?:{MONTH}(?: 20\d{{2}})? )?"
                r"(?:offer|promotion|campaign)\b"
            ),
            OFFER,
        ),
    ),
    (("monthly_campaign", "calendar-month-offer-terms", MONTHLY, OFFER),),
    (
        (
            "voucher",
            "reward-fulfilment-terms",
            r"terms|promotion|offer",
            (
                GIFT,
                r"qualifying order|eligible customers",
                (
                    r"(?:gift card|voucher) will be issued"
                    r"|will receive (?:a|an|their) [^.]{0,60}(?:gift card|voucher)"
                    r"|redeem (?:the|your) (?:gift card|voucher)"
                ),
            ),
        ),
    ),
    (
        (
            "targeted_promotion",
            "offer-with-targeting-terms",
            r"\b(?:terms|promotion|offer|campaign|launch)\b",
            (
                *OFFER,
                (
                    r"offer code|offer community|pre[- ]order build area|"
                    r"selected (?:postcodes|addresses)|notified by email your service is live"
                ),
            ),
        ),
    ),
)

SECONDARY_PATTERNS = {
    "reactivation": REACTIVATION + r"|\bproperty reactivation\b|^reactivation$",
    "new_customer": NEW_CUSTOMER,
    "existing_customer": r"\b(?:existing Gigaclear customers?|an existing customer|only available to existing customers|"
    r"existing customers? (?:who|with|can|are eligible))\b",
    "gift_card": GIFT,
    "free_months": r"\b(?:\d+|one|two|three|four|five|six|twelve) months? (?:of )?free\b"
    r"|\bfree for (?:the first )?(?:\d+|one|two|three|four|five|six|twelve) months?\b",
    "telephone_sales": r"\borders? placed (?:by telephone|over the phone|by calling)|"
    r"\b(?:when you|you can|you must) order (?:by phone|by telephone|over the phone|by calling)|"
    r"\bphone[- ]only offer|"
    r"\b(?:place|placing) (?:an? |their |your )?order (?:by calling|by telephone|by phone|over the phone)|"
    r"\boffer (?:is |will be )?(?:only |exclusively )?available (?:only |exclusively )?"
    r"(?:by (?:phone|telephone)|over the phone|"
    r"by (?:calling|phoning|ringing) (?:our |the |an? )?sales (?:team|advis[eo]r|line))\b|"
    r"\bto (?:claim|take up) (?:this|the) offer[, ]+(?:please )?"
    r"(?:call|phone|ring) (?:our |the )?sales team\b|"
    r"\b(?:call|phone|ring) (?:our |the )?sales team to (?:claim|take up) (?:this|the) offer\b",
    "postcode_pricing": r"(?:prices?|pricing) (?:depends?|dependant|varies|vary) (?:on|by) (?:participating )?postcodes?"
    r"|(?:prices?|offers?)[^.!?]{0,110}(?:participating|eligible) postcode areas",
    "previously_connected_property": PROPERTY,
    "affiliate": r"affiliate (?:websites?|links?|gift card offer|channels?|partners?)",
    "switching_credit": SWITCHING_CREDIT,
    "early_termination": TERMINATION,
    "eligibility_definition": r"(?:you )?qualif(?:y|ies) as (?:a )?[“\"']?new customer\b"
    r"|[“\"']?new customers?[”\"']? (?:means|is defined as|are defined as)\b",
    "black_friday": r"\bBlack Friday\b",
}


def classify(url, title, tree):
    """Classify the parsed original retained response and keep the matched signals."""
    if isinstance(tree, Element):
        loc = next((n.text for n in tree.findall(".//{*}loc") if n.text), None)
        if tree.tag.rsplit("}", 1)[-1] in {"urlset", "sitemapindex"} and loc:
            return Classification(
                Match(
                    "discovery",
                    "xml-sitemap-locations",
                    (
                        Signal("XML root", tree.tag),
                        Signal("first XML loc", _clean(loc)[:200]),
                    ),
                )
            )
        return Classification(
            Match("unknown", "no-primary-rule", (Signal("XML root", tree.tag),)),
            issue="unknown",
        )

    main = tree.main
    # Link text is useful to establish navigation, but linked terms and offers
    # do not provide substantive clauses about the current document.
    body = Signal("main text", _main_text(main))
    headings = tuple(
        Signal(f"{node.name} #{i}", _clean(node.get_text(" ", strip=True)))
        for i, node in enumerate(main.select("h1,h2,h3,h4,h5,h6"), 1)
        if node.get_text(strip=True)
    )
    subject = tuple(h for h in headings if h.location.startswith("h1 ")) or headings[:1]
    subject += (Signal("title", _clean(title)),)
    secondary = tuple(
        Match(label, f"material-{label.replace('_', '-')}", (signal,))
        for label, pattern in SECONDARY_PATTERNS.items()
        if (signal := _find(pattern, (*headings, body), context=True))
    )
    directive = _find(
        r"find links to|select (?:from the options|a promotion)|choose (?:from|the .{0,30} below)"
        r"|(?:links to|select) .{0,60}(?:terms|conditions)",
        (body,),
        context=True,
    )
    links = {}
    for anchor in main.select("a[href]"):
        href = anchor["href"].strip()
        label = _clean(anchor.get_text(" ", strip=True))
        if (
            href
            and not href.startswith(("#", "mailto:", "tel:", "javascript:"))
            and re.search(r"terms|conditions", label, re.IGNORECASE)
        ):
            links.setdefault(href, Signal("main link text", label[:200]))
    if directive and len(links) >= 2:
        return Classification(
            Match(
                "navigation",
                "document-directory",
                (directive, *list(links.values())[:2]),
            )
        )

    candidates = []
    for tier in PRIMARY_TIERS:
        matches = []
        for label, rule, subject_pattern, requirements in tier:
            if heading := _find(subject_pattern, subject):
                support = [
                    _find(pattern, (body,), context=True) for pattern in requirements
                ]
                if all(support):
                    matches.append(Match(label, rule, (heading, *support)))
        if matches:
            if len(matches) == 1:
                return Classification(matches[0], secondary)
            candidates = matches
            break

    fallback = Match(
        "unknown",
        "conflicting-primary-signals" if candidates else "no-primary-rule",
        (
            Signal(subject[0].location, subject[0].excerpt[:200]),
            Signal("source URL", url[:200]),
        ),
    )
    return Classification(
        fallback, secondary, tuple(candidates), "ambiguous" if candidates else "unknown"
    )
