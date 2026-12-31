"""Offline classification rules, history, attribution and reports."""

import csv
import io
import sqlite3
from contextlib import closing
from xml.etree import ElementTree

import pytest
from bs4 import BeautifulSoup

from gigaclear_watch import archive
from gigaclear_watch.analysis.classification import RULESET_VERSION, classify
from gigaclear_watch.analysis.cli import main
from gigaclear_watch.analysis.database import connect_read_only
from gigaclear_watch.analysis.runner import rebuild_analysis
from gigaclear_watch.discovery import INDEX, SITEMAP

URL = f"{INDEX}/unseen-page"
OFFER = (
    "Advertised prices are only available to new Gigaclear customers placing orders "
    "for a residential package. This offer is only available during the promotional period."
)


def html(heading, body, *, title=None):
    return (
        f"<title>{title or heading} | Gigaclear</title>"
        f"<main><h1>{heading}</h1><p>{body}</p></main>"
    ).encode()


def example(heading, body, *, title=None, url=URL):
    tree = BeautifulSoup(html(heading, body, title=title), "html.parser")
    return classify(url, tree.title.get_text(), tree)


@pytest.mark.parametrize(
    ("expected", "heading", "body"),
    [
        (
            "navigation",
            "Residential Terms and Conditions",
            (
                'Select from the options below. <a href="/one">First terms</a> '
                '<a href="/two">Second terms</a>.'
            ),
        ),
        (
            "residential_contract",
            "Residential Customer Terms and Conditions July 2026",
            (
                "These are the terms and conditions on which we supply broadband. "
                "See your Order Confirmation. 1. Our Contract."
            ),
        ),
        (
            "product_terms",
            "Smart WiFi Service Terms and Conditions",
            (
                "These terms and conditions apply in addition to broadband terms. "
                "The Smart WiFi equipment must be returned."
            ),
        ),
        ("monthly_campaign", "Terms and Conditions: September & October 2026", OFFER),
        (
            "targeted_promotion",
            "Terms and Conditions: Village Connect",
            OFFER + " Use the offer code at selected properties.",
        ),
        (
            "price_match",
            "Price Match August 2025",
            (
                "Submit a claim showing the Competitor Service is offered at a lower price. "
                "The effective monthly comparison rate accounts for all fees."
            ),
        ),
        ("flash_sale", "Summer Flash Sale July 2026", OFFER),
        (
            "voucher",
            "October 2026 Voucher Terms",
            (
                "Customers who place a qualifying order will receive a gift card. "
                "The gift card will be issued after activation."
            ),
        ),
        (
            "reactivation",
            "Property Reactivation Offer",
            OFFER + " This offer applies to previously connected properties.",
        ),
        (
            "referral",
            "Refer a Friend Scheme",
            "The referrer shares their referral link. An Amazon voucher will be issued.",
        ),
        (
            "recontract",
            "Recontract Voucher Promotion Terms",
            "Existing customers eligible to recontract will receive a Gift Card.",
        ),
        (
            "switching",
            "In-Contract Offer",
            "Switch to us now while still in your current broadband contract.",
        ),
        (
            "charges",
            "Early Termination Charges",
            "How much will we charge? We calculate the charge based on your remaining term.",
        ),
        (
            "compensation",
            "Switch Compensation Scheme",
            "If there is a delay or we missed an installation appointment, you get a bill credit.",
        ),
        (
            "community",
            "Rural Sports Club Fund",
            "Place a qualifying order and your sports club receives an equipment reward.",
        ),
        (
            "advertising_evidence",
            "Claims Verification",
            "Average broadband speed is reported against Ofcom data and the median average.",
        ),
        ("unknown", "Welcome to Gigaclear", "Broadband services for the village."),
    ],
)
def test_primary_categories(expected, heading, body):
    result = example(heading, body)
    assert result.primary.label == expected
    assert result.primary.signals
    assert all(signal.location and signal.excerpt for signal in result.primary.signals)


def test_xml_discovery():
    tree = ElementTree.fromstring(
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{URL}</loc></url></urlset>"
    )
    result = classify(SITEMAP, "Sitemap", tree)
    assert result.primary.label == "discovery"
    assert result.primary.signals[1].excerpt == URL


@pytest.mark.parametrize(
    "heading",
    [
        "Terms and Conditions: January 2025",
        "Terms and Conditions: March 2026",
        "February 2034 Promotion Terms and Conditions",
        "March and April 2035",
    ],
)
def test_monthly_campaign_formats_and_unseen_months(heading):
    assert example(heading, OFFER).primary.label == "monthly_campaign"


@pytest.mark.parametrize(
    "heading",
    [
        "Terms Exclusive Offer: March 2026",
        "Exclusive Offer June 2042",
        "Exclusive June 2042 Offer",
        "Targeted Broadband Promotion",
    ],
)
def test_explicit_targeted_headings_with_offer_terms(heading):
    result = example(heading, OFFER, title="June 2042 Promotion Terms and Conditions")
    assert result.primary.label == "targeted_promotion"
    assert result.primary.rule == "explicit-exclusive-or-targeted-offer"
    assert result.primary.signals[0].excerpt == heading
    assert {match.label for match in result.secondary} == {"new_customer"}


def test_exclusive_wording_needs_a_main_offer_heading_and_substantive_terms():
    assert (
        example("Exclusive Offer June 2042", "Contact us for more details.").issue
        == "unknown"
    )
    result = example(
        "Terms and Conditions: June 2042",
        OFFER
        + "</p><h2>Exclusive offer for selected addresses</h2><p>See availability.",
    )
    assert result.primary.label == "monthly_campaign"


@pytest.mark.parametrize(
    "wording",
    [
        "This offer is only available by calling our Sales team.",
        "The offer is available exclusively by phoning the sales line.",
        "To claim this offer, please ring our sales team.",
        "Call our sales team to take up this offer.",
    ],
)
def test_telephone_sales_cites_offer_wording(wording):
    result = example("Terms and Conditions: June 2042", OFFER + " " + wording)
    label = next(
        match for match in result.secondary if match.label == "telephone_sales"
    )
    assert wording.rstrip(".") in label.signals[0].excerpt


@pytest.mark.parametrize(
    "wording",
    [
        "Call our general enquiries telephone number.",
        "Call our support team for help with WiFi.",
        "To cancel this offer please telephone our sales team.",
        "Please cancel your order by telephone.",
        "Customer support is only available by phone.",
        "If you have a question about this offer, call your existing provider.",
    ],
)
def test_telephone_sales_requires_ordering_or_claiming(wording):
    result = example("Terms and Conditions: June 2042", OFFER + " " + wording)
    assert "telephone_sales" not in {match.label for match in result.secondary}


@pytest.mark.parametrize(
    ("wording", "cue"),
    [
        (
            (
                "The monthly price of our broadband service will be set to zero from activation "
                "up to the previous ISP’s contract end date."
            ),
            "previous ISP’s contract end date",
        ),
        (
            (
                "Bill credit (available to new residential customers who have months remaining on their "
                "broadband contract with their existing provider)."
            ),
            "existing provider",
        ),
        (
            (
                "A bill credit applies once your service is installed.</p><p>"
                "To qualify, customers must have months remaining on their existing broadband contract."
            ),
            "existing broadband contract",
        ),
    ],
)
def test_switching_credit_cites_support_and_contract_link(wording, cue):
    result = example("Terms and Conditions: June 2042", OFFER + " " + wording)
    label = next(
        match for match in result.secondary if match.label == "switching_credit"
    )
    assert cue in label.signals[0].excerpt


@pytest.mark.parametrize(
    "wording",
    [
        "First six months free. Check whether your current contract ends before switching.",
        "Half price for the first three months, then £30 per month.",
        "The winner receives six months of free broadband as their prize.",
        "We award a referral bill credit when your friend activates their service.",
        "A bill credit for missed appointments is available even if your previous contract ends this month.",
        "A generic account credit will apply while we check your previous ISP's contract end date.",
    ],
)
def test_switching_credit_requires_credit_tied_to_earlier_contract(wording):
    result = example("Terms and Conditions: June 2042", OFFER + " " + wording)
    assert "switching_credit" not in {match.label for match in result.secondary}


def test_monthly_campaign_with_reactivation_and_reward_subsections():
    result = example(
        "Terms and Conditions: November 2031",
        OFFER + "</p><h2>Reactivation</h2><p>"
        "Previously connected properties qualify for 6 months free. "
        "Customers with a qualifying order receive a gift card. The gift card will be issued by email.",
    )
    labels = {match.label: match for match in result.secondary}
    assert result.primary.label == "monthly_campaign"
    assert set(labels) == {
        "reactivation",
        "gift_card",
        "new_customer",
        "free_months",
        "previously_connected_property",
    }
    assert labels["reactivation"].signals[0].location == "h2 #2"


def test_prevents_unfounded_primary_categories_and_labels():
    result = example(
        "November 2031 broadband prices",
        'See <a href="/terms">Residential Customer Terms and Conditions</a>. '
        'Broadband starts at £30. See <a href="/black-friday">Black Friday offers</a>. '
        "This speed comparison shows prices from another provider.",
        url=f"{INDEX}/monthly-price-match-voucher",
    )
    assert result.issue == "unknown"
    assert not result.secondary
    monthly = example(
        "November 2031", OFFER + " Our list price applies to existing customers."
    )
    assert {match.label for match in monthly.secondary} == {"new_customer"}
    explicitly_named = example(
        "November 2031", OFFER + " Black Friday offer available here."
    )
    assert "black_friday" in {match.label for match in explicitly_named.secondary}


def test_equal_primary_signals_are_reviewed_in_predictable_order():
    result = example(
        "Price Match and Flash Sale",
        OFFER + " Submit a claim if a competitor can offer a lower price.",
    )
    assert result.primary.label == "unknown"
    assert result.issue == "ambiguous"
    assert [match.label for match in result.competing] == ["price_match", "flash_sale"]


def _build(path, pages, *, discover=False):
    with closing(sqlite3.connect(path)) as db:
        archive.initialise(db)
        for url, source, body in pages:
            archive.check(db, url, source, lambda _, body=body: body, discover=discover)


def _report(output, capsys, *args):
    assert main(["--output", str(output), *args]) == 0
    return capsys.readouterr().out


def _csv(output, capsys, *args):
    return list(
        csv.DictReader(
            io.StringIO(_report(output, capsys, "--documents", "--csv", *args))
        )
    )


def test_reports_reversions_history_filters_and_attribution(tmp_path, capsys):
    source, output = tmp_path / "source.sqlite3", tmp_path / "analysis.sqlite3"
    monthly = html(
        "July 2031",
        OFFER
        + "</p><h2>Reactivation</h2><p>Available in previously connected properties.",
    )
    voucher = html(
        "Voucher Terms", OFFER + " You will receive a gift card for your order."
    )
    unknown_url = f"{INDEX}/another"
    ambiguous_url = f"{INDEX}/mixed"
    _build(
        source,
        [(URL, "index", body) for body in (monthly, voucher, monthly)]
        + [
            (
                unknown_url,
                "index",
                html("Unrecognised", "Unrelated text for the archived page. " * 5),
            ),
            (
                ambiguous_url,
                "index",
                html(
                    "Price Match and Flash Sale",
                    OFFER + " Submit a claim if a competitor offers a lower price.",
                ),
            ),
        ],
    )
    assert main(["--archive", str(source), "--output", str(output)]) == 0
    assert "Classification review issues: 2" in capsys.readouterr().out
    before = output.read_bytes()
    latest = _csv(
        output, capsys, "--category", "monthly_campaign", "--label", "reactivation"
    )
    assert len(latest) == 1
    assert latest[0]["title"] == "July 2031 | Gigaclear"
    assert latest[0]["last_observation_id"] == "3"
    history = _csv(output, capsys, "--history")
    assert [
        (row["primary_category"], row["last_observation_id"])
        for row in history
        if row["url"] == URL
    ] == [("monthly_campaign", "3"), ("voucher", "2")]
    assert _csv(output, capsys, "--category", "voucher") == []
    review = _csv(output, capsys, "--review")
    assert {row["classification_review"] for row in review} == {"unknown", "ambiguous"}
    summary = _report(output, capsys, "--classifications")
    assert "Total distinct documents: 3" in summary
    assert "Classified documents: 1" in summary
    assert "Unknown documents: 2" in summary
    assert "Evidence integrity issues (whole archive): 0" in summary
    reason = _report(output, capsys, "--explain", URL)
    assert "calendar-month-offer-terms" in reason
    assert "h2 #2: Reactivation" in reason
    assert latest[0]["evidence_key"] in reason
    ambiguous = _report(output, capsys, "--explain", ambiguous_url)
    assert (
        "named-flash-sale" in ambiguous and "competitor-price-match-claim" in ambiguous
    )
    assert output.read_bytes() == before
    with closing(connect_read_only(output)) as db:
        assert db.execute(
            """SELECT DISTINCT e.kind,c.implementation_version
            FROM classifications c JOIN evidence e USING(evidence_key)"""
        ).fetchall() == [("content_version", RULESET_VERSION)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_listing_status_uses_latest_seed_pass_and_marks_historical_urls(
    tmp_path, capsys
):
    source, output = tmp_path / "source.sqlite3", tmp_path / "analysis.sqlite3"
    gone = f"{INDEX}/gone"

    def index(url):
        return html(
            "Terms", f'<a href="{url}">Campaign Terms</a>' + "Index introduction. " * 8
        )

    def sitemap(url):
        return f"<urlset><url><loc>{url}</loc></url></urlset>".encode()

    _build(
        source,
        [
            (INDEX, "seed", index(gone)),
            (SITEMAP, "seed", sitemap(gone)),
            (gone, "index", html("September 2030", OFFER)),
            (INDEX, "seed", index(URL)),
            (SITEMAP, "seed", sitemap(URL)),
            (URL, "index", html("October 2030", OFFER)),
        ],
    )
    rebuild_analysis(source, output)
    capsys.readouterr()
    rows = {row["url"]: row for row in _csv(output, capsys)}
    assert rows[gone]["listing_status"] == "no_longer_listed"
    assert rows[URL]["listing_status"] == "listed"
    assert rows[INDEX]["listing_status"] == "seed"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("UPDATE checks SET status='error',digest=NULL WHERE id=5")
    rebuild_analysis(source, output)
    rows = {row["url"]: row for row in _csv(output, capsys)}
    assert rows[gone]["listing_status"] == rows[URL]["listing_status"] == "unknown"


def test_unverified_content_never_classified_even_with_structural_snapshot(
    tmp_path, capsys
):
    source, output = tmp_path / "source.sqlite3", tmp_path / "analysis.sqlite3"
    corrupt_url = f"{INDEX}/corrupt"
    _build(
        source,
        [
            (URL, "index", html("July 2031", OFFER)),
            (corrupt_url, "index", html("August 2031", OFFER)),
        ],
    )
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("UPDATE versions SET raw_gzip=NULL WHERE url=?", (URL,))
        db.execute("UPDATE versions SET raw_gzip=x'00' WHERE url=?", (corrupt_url,))
    assert main(["--archive", str(source), "--output", str(output)]) == 2
    capsys.readouterr()
    rows = _csv(output, capsys, "--review")
    assert len(rows) == 2
    assert {row["verification_status"] for row in rows} == {"missing", "corrupt"}
    assert {row["primary_category"] for row in rows} == {""}
    assert {row["classification_review"] for row in rows} == {""}


INDEX_LEGAL = "https://www.gigaclear.com/legal/charges-guide"
SITEMAP_HELP = "https://www.gigaclear.com/help-support/in-contract-offer"
VOUCHER_URL = f"{INDEX}/voucher"


def _seed_index(base="https://www.gigaclear.com/legal/", extra="charges-guide"):
    return (
        f'<base href="{base}">'
        f"<title>Campaign terms | Gigaclear</title><main><h1>Campaign terms</h1>"
        f"<p>Select from the options below to read the terms and conditions.</p>"
        f'<a href="{URL}">Campaign terms</a><a href="{extra}">Other terms</a></main>'
    ).encode()


def _seed_sitemap(*targets):
    return (
        "<urlset>"
        + "".join(f"<url><loc>{u}</loc></url>" for u in targets)
        + "</urlset>"
    ).encode()


def _listing(output, capsys):
    capsys.readouterr()
    return {row["url"]: row["listing_status"] for row in _csv(output, capsys)}


def test_listing_resolves_seed_references_and_excludes_campaign_only_links(
    tmp_path, capsys
):
    source, output = tmp_path / "archive.sqlite3", tmp_path / "analysis.sqlite3"
    _build(
        source,
        [
            (INDEX, "seed", _seed_index()),
            (SITEMAP, "seed", _seed_sitemap(URL, "/help-support/in-contract-offer")),
            (
                URL,
                "index+sitemap",
                html(
                    "June 2035", OFFER + f' <a href="{VOUCHER_URL}">Voucher terms</a>'
                ),
            ),
            (INDEX_LEGAL, "extended-current", html("Charges guide", OFFER)),
            (SITEMAP_HELP, "extended-current", html("In-Contract Offer", OFFER)),
            (VOUCHER_URL, "extended-current", html("Voucher Terms", OFFER)),
        ],
        discover=True,
    )
    rebuild_analysis(source, output)
    statuses = _listing(output, capsys)
    assert statuses[INDEX] == statuses[SITEMAP] == "seed"
    assert statuses[INDEX_LEGAL] == statuses[SITEMAP_HELP] == "listed"
    assert statuses[VOUCHER_URL] == "outside_seed_list"


def test_latest_structural_snapshot_detects_removed_additional_index_path(
    tmp_path, capsys
):
    source, output = tmp_path / "archive.sqlite3", tmp_path / "analysis.sqlite3"
    _build(
        source,
        [
            (INDEX, "seed", _seed_index()),
            (SITEMAP, "seed", _seed_sitemap(URL)),
            (INDEX_LEGAL, "extended-current", html("Charges guide", OFFER)),
            (
                INDEX,
                "seed",
                _seed_index(
                    "https://www.gigaclear.com/help-support/", extra="charges-guide"
                ),
            ),
            (SITEMAP, "seed", _seed_sitemap(f"{INDEX}/second")),
        ],
    )
    with closing(sqlite3.connect(source)) as db:
        assert db.execute(
            "SELECT COUNT(*) FROM versions WHERE url=?", (INDEX,)
        ).fetchone() == (1,)
        assert db.execute(
            "SELECT COUNT(*) FROM structural_snapshots WHERE url=?", (INDEX,)
        ).fetchone() == (2,)
    rebuild_analysis(source, output)
    statuses = _listing(output, capsys)
    assert statuses[INDEX_LEGAL] == "no_longer_listed"


def test_live_seed_links_detect_sitemap_changes_without_new_digest(tmp_path, capsys):
    source, output = tmp_path / "archive.sqlite3", tmp_path / "analysis.sqlite3"
    _build(
        source,
        [
            (INDEX, "seed", _seed_index()),
            (SITEMAP, "seed", _seed_sitemap(URL, SITEMAP_HELP)),
            (SITEMAP_HELP, "extended-current", html("In-Contract Offer", OFFER)),
            (INDEX, "seed", _seed_index()),
            (SITEMAP, "seed", _seed_sitemap(URL)),
        ],
        discover=True,
    )
    with closing(sqlite3.connect(source)) as db:
        assert db.execute(
            "SELECT COUNT(*) FROM versions WHERE url=?", (SITEMAP,)
        ).fetchone() == (1,)
    rebuild_analysis(source, output)
    assert _listing(output, capsys)[SITEMAP_HELP] == "no_longer_listed"


@pytest.mark.parametrize(
    "incomplete", ["missing_index", "missing_sitemap", "stale_sitemap_body"]
)
def test_listing_is_unknown_with_incomplete_or_unverifiable_seed_pair(
    tmp_path, capsys, incomplete
):
    source, output = tmp_path / "archive.sqlite3", tmp_path / "analysis.sqlite3"
    index = (INDEX, "seed", _seed_index())
    sitemap = (SITEMAP, "seed", _seed_sitemap(URL, SITEMAP_HELP))
    _build(
        source,
        [
            index,
            sitemap,
            (SITEMAP_HELP, "extended-current", html("In-Contract Offer", OFFER)),
        ],
    )
    _build(
        source,
        {
            "missing_index": [sitemap],
            "missing_sitemap": [index],
            "stale_sitemap_body": [index, sitemap],
        }[incomplete],
    )
    rebuild_analysis(source, output)
    assert _listing(output, capsys)[SITEMAP_HELP] == "unknown"


def test_legacy_seed_listing_uses_verified_bodies_from_the_observations(
    tmp_path, capsys
):
    source, output = tmp_path / "archive.sqlite3", tmp_path / "analysis.sqlite3"
    _build(
        source,
        [
            (INDEX, "seed", _seed_index()),
            (SITEMAP, "seed", _seed_sitemap(URL, SITEMAP_HELP)),
            (INDEX_LEGAL, "extended-current", html("Charges guide", OFFER)),
            (SITEMAP_HELP, "extended-current", html("In-Contract Offer", OFFER)),
        ],
    )
    with closing(sqlite3.connect(source)) as db, db:
        for table in (
            "discovery_queue",
            "discovery_scans",
            "discovery_links",
            "http_outcomes",
            "structural_checks",
            "structural_snapshots",
        ):
            db.execute(f"DROP TABLE {table}")
    rebuild_analysis(source, output)
    statuses = _listing(output, capsys)
    assert statuses[INDEX_LEGAL] == statuses[SITEMAP_HELP] == "listed"
