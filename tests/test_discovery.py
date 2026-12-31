import sqlite3
from contextlib import closing

import httpx
import pytest

import watch
from gigaclear_watch import collector, discovery

CAMPAIGN = watch.INDEX + "/terms-and-conditions-october-2026"
VOUCHER = watch.INDEX + "/voucher-october26"
APPROVED = sorted(watch.ORIGIN + path for path in discovery.ADDITIONAL_PATHS)


def html(markup="", base=""):
    return f"{base}<title>Gigaclear terms</title><main>{'Terms ' * 24}{markup}</main>".encode()


def sitemap(*urls):
    return (
        "<urlset>"
        + "".join(f"<url><loc>{url}</loc></url>" for url in urls)
        + "</urlset>"
    ).encode()


def link(url, text="here"):
    return f'<a href="{url}">{text}</a>'


def site(body=None, *extra_locs):
    return {
        watch.INDEX: html(link(CAMPAIGN)),
        watch.SITEMAP: sitemap(CAMPAIGN, *extra_locs),
        CAMPAIGN: body or html(),
    }


@pytest.fixture
def db(tmp_path):
    with closing(sqlite3.connect(tmp_path / "archive.sqlite3")) as conn:
        yield conn


def replay(db, directory, responses):
    requested = []

    def download(url):
        requested.append(url)
        body = responses[url]
        if isinstance(body, int):
            httpx.Response(body, request=httpx.Request("GET", url)).raise_for_status()
        return body

    result = watch.collect(db, directory, download)
    assert len(requested) == len(set(requested))
    return result, requested


def test_current_voucher_duplicate_refs_cycles_and_unchanged_content(
    db, tmp_path, capsys
):
    other = watch.INDEX + "/november"
    deeper = watch.INDEX + "/deeper"
    old = html(link("https://example.com/voucher") * 2 + link(CAMPAIGN, "self"))
    responses = site(old, other)
    responses[other] = html(link(CAMPAIGN, "October"))
    assert replay(db, tmp_path, responses) == (
        0,
        [watch.INDEX, watch.SITEMAP, other, CAMPAIGN],
    )

    responses[CAMPAIGN] = old.replace(
        b"https://example.com/voucher", b"voucher-october26"
    )
    responses[other] = html(link(VOUCHER, "voucher terms") + link(CAMPAIGN))
    responses[VOUCHER] = html(link(deeper) + link(CAMPAIGN) + link("#self"))
    for _ in range(2):
        assert replay(db, tmp_path, responses)[1][-1] == VOUCHER
    assert db.execute(
        "SELECT status FROM checks WHERE url=? ORDER BY id", (CAMPAIGN,)
    ).fetchall() == [("new",), ("unchanged",), ("unchanged",)]
    assert db.execute(
        """
        SELECT d.source_url,d.href,d.link_text,d.source,d.depth,c.url
        FROM discovery_links d JOIN checks c ON c.id=d.last_live_check_id
        WHERE d.target_url=? ORDER BY 1
        """,
        (VOUCHER,),
    ).fetchall() == [
        (other, VOUCHER, "voucher terms", "campaign", 2, other),
        (CAMPAIGN, "voucher-october26", "here", "campaign", 2, CAMPAIGN),
    ]
    assert db.execute(
        "SELECT COUNT(*) FROM discovery_links WHERE source_url=?", (VOUCHER,)
    ).fetchone() == (0,)
    assert db.execute(
        "SELECT COUNT(*) FROM discovery_links WHERE href='https://example.com/voucher'"
    ).fetchone() == (1,)
    assert "No longer listed" not in capsys.readouterr().out
    watch.summary(tmp_path)
    assert (
        "Extended discovery checks: 1 current, 0 historical" in capsys.readouterr().out
    )


def test_allowlist_all_five_and_preserve_seed_digests(db, tmp_path):
    responses = site()
    responses[watch.INDEX] = html(link(CAMPAIGN) + link("/not-allowed", "More"))
    assert replay(db, tmp_path, responses)[0] == 0
    seed_digests = dict(db.execute("SELECT url,digest FROM checks WHERE source='seed'"))
    responses[watch.SITEMAP] = sitemap(
        CAMPAIGN,
        *APPROVED,
        watch.ORIGIN + "/legal",
        "https://example.org/legal/charges-guide",
    )
    responses[watch.INDEX] = html(link(CAMPAIGN) + link(APPROVED[0], "More"))
    responses.update(dict.fromkeys(APPROVED, html(link(watch.INDEX + "/deeper"))))
    assert replay(db, tmp_path, responses) == (
        0,
        [watch.INDEX, watch.SITEMAP, CAMPAIGN, *APPROVED],
    )
    assert db.execute(
        "SELECT status FROM checks WHERE source='seed' ORDER BY id"
    ).fetchall() == [
        ("new",),
        ("new",),
        ("unchanged",),
        ("unchanged",),
    ]
    assert (
        dict(
            db.execute("SELECT url,digest FROM checks WHERE source='seed' ORDER BY id")
        )
        == seed_digests
    )
    assert db.execute(
        "SELECT COUNT(*) FROM discovery_links WHERE source='sitemap' AND target_url IS NULL"
    ).fetchone() == (2,)
    assert db.execute(
        "SELECT resolved_url,source,depth FROM discovery_links WHERE target_url=? ORDER BY source",
        (APPROVED[0],),
    ).fetchall() == [
        (APPROVED[0], "index", 1),
        (APPROVED[0], "sitemap", 1),
    ]


@pytest.mark.parametrize(
    ("base", "raw", "resolved", "eligible"),
    [
        ("", "voucher-october26?ref=test#terms", VOUCHER + "?ref=test#terms", VOUCHER),
        (
            '<base href="https://gigaclear.com/legal/">',
            "charges-guide",
            "https://gigaclear.com/legal/charges-guide",
            watch.ORIGIN + "/legal/charges-guide",
        ),
        (
            '<base href="//example.org/legal/">',
            "charges-guide",
            "https://example.org/legal/charges-guide",
            None,
        ),
        ('<base href="https://[invalid">', "voucher-october26", VOUCHER, VOUCHER),
        (
            '<base href="http://gigaclear.com/legal/">',
            "charges-guide",
            "http://gigaclear.com/legal/charges-guide",
            None,
        ),
        (
            "",
            "https://gigaclear.com:443/legal/charges-guide",
            "https://gigaclear.com:443/legal/charges-guide",
            None,
        ),
        (
            "",
            "https://sub.gigaclear.com/legal/charges-guide",
            "https://sub.gigaclear.com/legal/charges-guide",
            None,
        ),
        (
            "",
            "https://gigaclear.com@outside.test/legal/charges-guide",
            "https://gigaclear.com@outside.test/legal/charges-guide",
            None,
        ),
        (
            "",
            "/legal/charges-guide/other",
            watch.ORIGIN + "/legal/charges-guide/other",
            None,
        ),
        (
            "",
            "/help-support/home-phone-charges-guide",
            watch.ORIGIN + "/help-support/home-phone-charges-guide",
            None,
        ),
        ("", "/downloads/terms.pdf", watch.ORIGIN + "/downloads/terms.pdf", None),
        ("", "https://[invalid", "", None),
    ],
)
def test_relative_bases_and_exclusions(db, tmp_path, base, raw, resolved, eligible):
    responses = site(html(link(raw), base))
    targets = [eligible] if eligible else []
    responses.update(dict.fromkeys(targets, html()))
    assert replay(db, tmp_path, responses) == (
        0,
        [watch.INDEX, watch.SITEMAP, CAMPAIGN, *targets],
    )
    assert db.execute(
        "SELECT href,resolved_url,target_url FROM discovery_links WHERE source_url=?",
        (CAMPAIGN,),
    ).fetchall() == [(raw, resolved, eligible)]


def test_budget_includes_sitemap_exceptions_and_deferred_progress(db, tmp_path, capsys):
    children = [watch.INDEX + f"/extra-{number:02d}" for number in range(12)]
    targets = set(children + APPROVED)
    responses = site(html("".join(map(link, children))), *APPROVED)
    responses.update(dict.fromkeys(targets, html()))
    _, first = replay(db, tmp_path, responses)
    assert len(first[3:]) == 10
    _, second = replay(db, tmp_path, responses)
    assert len(second[3:]) == 10
    assert set(second[3:10]) == targets - set(first[3:])
    assert set(first[3:]) | set(second[3:]) == targets
    assert "10 checked, 7 deferred" in capsys.readouterr().out


def test_queue_progress_with_continuous_arrivals_and_reopened_database(tmp_path):
    archive = tmp_path / "archive.sqlite3"
    original = [watch.INDEX + f"/z-original-{i:02}" for i in range(13)]
    targets = list(original)
    arrivals = []
    attempted = []
    for collection in range(6):
        if collection:
            # Each batch sorts ahead of all earlier arrivals and the original URLs.
            batch = [watch.INDEX + f"/a-{10 - collection:02}-{i:02}" for i in range(10)]
            arrivals.append(batch)
            targets.extend(batch)
        responses = site(html("".join(map(link, targets))))
        responses.update(dict.fromkeys(targets, html()))
        with closing(sqlite3.connect(archive)) as db:
            result, requested = replay(db, tmp_path, responses)
            assert result == 0
            extra = requested[3:]
            assert len(extra) == 10
            attempted.append(extra)
            assert db.execute("SELECT COUNT(*) FROM discovery_queue").fetchone() == (
                len(targets),
            )

    assert attempted[0] == original[:10]
    assert attempted[1] == original[10:] + original[:7]
    assert attempted[2] == original[7:10] + arrivals[0][:7]
    assert attempted[3][:3] == arrivals[0][7:]
    assert set(original + arrivals[0]).issubset(set().union(*attempted))


def test_settled_target_leaves_queue_and_rejoins_at_back(db, tmp_path):
    others = [watch.INDEX + f"/z-other-{i:02}" for i in range(10)]
    responses = site(html(link(VOUCHER)))
    responses[VOUCHER] = html()
    assert replay(db, tmp_path, responses)[1][3:] == [VOUCHER]

    responses[CAMPAIGN] = html("".join(map(link, others)))
    responses.update(dict.fromkeys(others, html()))
    assert replay(db, tmp_path, responses)[1][3:] == others
    assert (
        db.execute("SELECT url FROM discovery_queue WHERE url=?", (VOUCHER,)).fetchone()
        is None
    )

    responses[CAMPAIGN] = html(link(VOUCHER) + "".join(map(link, others)))
    assert replay(db, tmp_path, responses)[1][3:] == others
    assert replay(db, tmp_path, responses)[1][3] == VOUCHER


def test_stable_queue_below_limit_and_upgrade_from_gc04d(db, tmp_path):
    targets = [VOUCHER, *APPROVED[:2]]
    responses = site(html(link(VOUCHER)), *APPROVED[:2])
    responses.update(dict.fromkeys(targets, html()))
    assert replay(db, tmp_path, responses)[1][3:] == sorted(targets)
    # Existing GC-04d archives have checks and provenance but no queue table.
    with db:
        db.execute("DROP TABLE discovery_queue")
    assert replay(db, tmp_path, responses)[1][3:] == sorted(targets)
    queue = db.execute("SELECT * FROM discovery_queue ORDER BY url").fetchall()
    watch.initialise(db)
    for _ in range(2):
        assert replay(db, tmp_path, responses)[1][3:] == sorted(targets)
        assert (
            db.execute("SELECT * FROM discovery_queue ORDER BY url").fetchall() == queue
        )
    assert len(queue) == len(targets)


def test_direct_seed_targets_use_resolved_base_without_changing_digest(db, tmp_path):
    second = watch.INDEX + "/another-campaign"
    responses = site()
    index = html(link(CAMPAIGN) + link("another-campaign"))
    responses[watch.INDEX] = index
    assert replay(db, tmp_path, responses)[1] == [watch.INDEX, watch.SITEMAP, CAMPAIGN]
    responses[watch.INDEX] = f'<base href="{watch.INDEX}/">'.encode() + index
    responses[second] = html()
    assert replay(db, tmp_path, responses)[1] == [
        watch.INDEX,
        watch.SITEMAP,
        second,
        CAMPAIGN,
    ]
    assert db.execute(
        "SELECT status FROM checks WHERE url=? ORDER BY id", (watch.INDEX,)
    ).fetchall() == [
        ("new",),
        ("unchanged",),
    ]


def test_later_extended_capture_of_old_direct_child_never_expands(db, tmp_path):
    deeper = watch.INDEX + "/deeper"
    responses = site(None, VOUCHER)
    responses[VOUCHER] = html("Original voucher terms")
    assert replay(db, tmp_path, responses)[1][-1] == VOUCHER

    responses[watch.SITEMAP] = sitemap(CAMPAIGN)
    responses[CAMPAIGN] = html(link(VOUCHER))
    responses[VOUCHER] = html(link(deeper))
    for _ in range(2):
        assert replay(db, tmp_path, responses) == (
            0,
            [watch.INDEX, watch.SITEMAP, CAMPAIGN, VOUCHER],
        )
    assert db.execute(
        "SELECT COUNT(*) FROM discovery_links WHERE target_url=?", (deeper,)
    ).fetchone() == (0,)
    assert db.execute(
        "SELECT source FROM checks WHERE url=? ORDER BY id", (VOUCHER,)
    ).fetchall() == [
        ("sitemap",),
        ("extended-current",),
        ("extended-current",),
    ]


def test_historical_supplemental_evidence_and_idempotence(db, tmp_path, monkeypatch):
    watch.initialise(db)
    original = html(link("https://example.com/voucher"))
    edited = html(link(VOUCHER))
    for body in (original, edited, original):
        watch.check(db, CAMPAIGN, "index", lambda _, b=body: b)
    responses = site(original)
    responses[VOUCHER] = html(link(watch.INDEX + "/deeper"))
    assert replay(db, tmp_path, responses) == (
        0,
        [watch.INDEX, watch.SITEMAP, CAMPAIGN, VOUCHER],
    )
    snapshot_id, latest = db.execute(
        "SELECT snapshot_id,last_live_check_id FROM discovery_links WHERE target_url=?",
        (VOUCHER,),
    ).fetchone()
    assert latest is None
    assert watch.read_structural_snapshot(db, snapshot_id).body == edited
    assert db.execute(
        "SELECT source FROM checks WHERE url=?", (VOUCHER,)
    ).fetchone() == ("extended-history",)
    watch.backfill_discovery(db)  # Include the seed bodies saved by the replay.
    links = db.execute(
        "SELECT * FROM discovery_links ORDER BY source_url,href"
    ).fetchall()
    scans = db.execute(
        "SELECT * FROM discovery_scans ORDER BY url,evidence_key"
    ).fetchall()

    def unexpected(*args):
        pytest.fail("Evidence was read a second time")

    monkeypatch.setattr(collector, "read_content_version", unexpected)
    monkeypatch.setattr(collector, "read_structural_snapshot", unexpected)
    watch.initialise(db)
    watch.backfill_discovery(db)
    assert (
        db.execute("SELECT * FROM discovery_links ORDER BY source_url,href").fetchall()
        == links
    )
    assert (
        db.execute("SELECT * FROM discovery_scans ORDER BY url,evidence_key").fetchall()
        == scans
    )
    assert replay(db, tmp_path, responses) == (
        0,
        [watch.INDEX, watch.SITEMAP, CAMPAIGN],
    )


def test_legacy_migration_skips_missing_and_corrupt_historical_evidence(db, tmp_path):
    watch.initialise(db)
    watch.check(db, CAMPAIGN, "index", lambda _: html(link(VOUCHER)))
    watch.check(db, CAMPAIGN, "index", lambda _: html(link(VOUCHER, "another version")))
    retained = db.execute("SELECT digest FROM versions ORDER BY captured").fetchall()
    with db:
        for table in (
            "discovery_links",
            "discovery_scans",
            "discovery_queue",
            "http_outcomes",
            "structural_checks",
            "structural_snapshots",
        ):
            db.execute(f"DROP TABLE {table}")
        db.execute("UPDATE versions SET raw_gzip=NULL WHERE digest=?", retained[0])
        db.execute(
            "UPDATE versions SET raw_gzip=? WHERE digest=?",
            (b"not gzip", retained[1][0]),
        )
    old = db.execute("SELECT * FROM versions ORDER BY captured").fetchall()
    assert replay(db, tmp_path, site()) == (0, [watch.INDEX, watch.SITEMAP, CAMPAIGN])
    assert (
        db.execute(
            "SELECT * FROM versions WHERE url=? ORDER BY captured LIMIT 2", (CAMPAIGN,)
        ).fetchall()
        == old
    )
    errors = [
        row[0]
        for row in db.execute(
            "SELECT error FROM discovery_scans WHERE error IS NOT NULL ORDER BY error"
        )
    ]
    assert len(errors) == 2
    assert errors[0].startswith("Invalid gzip response body")
    assert errors[1].startswith("No retained response body")
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("code", [404, 410])
def test_historical_unavailable_is_quiet_until_renewed_and_keeps_later_capture(
    db, tmp_path, capsys, code
):
    watch.initialise(db)
    watch.check(db, CAMPAIGN, "sitemap", lambda _: html(link(VOUCHER)))
    responses = site()
    responses[VOUCHER] = code
    assert replay(db, tmp_path, responses) == (
        0,
        [watch.INDEX, watch.SITEMAP, CAMPAIGN, VOUCHER],
    )
    assert db.execute(
        "SELECT status,status_code FROM checks JOIN http_outcomes ON checks.id=check_id"
    ).fetchall() == [("unavailable", code)]
    capsys.readouterr()
    watch.summary(tmp_path)
    summary = capsys.readouterr().out
    assert "Failed: 0" in summary
    assert "Historical targets unavailable: 1" in summary
    assert replay(db, tmp_path, responses) == (
        0,
        [watch.INDEX, watch.SITEMAP, CAMPAIGN],
    )
    assert db.execute("SELECT COUNT(*) FROM discovery_queue").fetchone() == (0,)

    responses[CAMPAIGN] = html(link(VOUCHER))
    assert replay(db, tmp_path, responses)[0] == 1  # The renewed link is active.
    responses[VOUCHER] = good = html("Voucher terms")
    assert replay(db, tmp_path, responses)[0] == 0
    digest = db.execute(
        "SELECT digest FROM versions WHERE url=?", (VOUCHER,)
    ).fetchone()[0]
    responses[VOUCHER] = code
    assert replay(db, tmp_path, responses)[0] == 1
    assert watch.read_content_version(db, VOUCHER, digest).body == good
    assert db.execute(
        "SELECT status FROM checks WHERE url=? ORDER BY id", (VOUCHER,)
    ).fetchall() == [
        ("unavailable",),
        ("error",),
        ("new",),
        ("error",),
    ]


@pytest.mark.parametrize("historical", [False, True])
def test_redirect_status_and_location_without_following(
    db, tmp_path, monkeypatch, historical
):
    target = "https://outside.test/voucher"
    responses = site(html(link(VOUCHER)))
    if historical:
        watch.initialise(db)
        watch.check(db, CAMPAIGN, "index", lambda _: responses[CAMPAIGN])
        responses[CAMPAIGN] = html()
    requested = []

    def handler(request):
        url = str(request.url)
        requested.append(url)
        if url == VOUCHER:
            return httpx.Response(302, headers={"Location": target})
        return httpx.Response(200, content=responses[url])

    monkeypatch.setattr(collector.time, "sleep", lambda _: None)
    with httpx.Client(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as client:
        assert watch.collect(db, tmp_path, lambda url: watch.fetch(client, url)) == 1
        assert requested == [watch.INDEX, watch.SITEMAP, CAMPAIGN, VOUCHER]
        if historical:
            requested.clear()
            assert (
                watch.collect(db, tmp_path, lambda url: watch.fetch(client, url)) == 0
            )
            assert requested == [watch.INDEX, watch.SITEMAP, CAMPAIGN]
            assert db.execute("SELECT COUNT(*) FROM discovery_queue").fetchone() == (0,)
    assert db.execute(
        "SELECT status,status_code,location FROM checks JOIN http_outcomes ON checks.id=check_id"
    ).fetchall() == [("error", 302, target)]
