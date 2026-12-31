import csv
import gzip
import hashlib
import sqlite3
import sys
from contextlib import closing

import httpx
import pytest

import watch
from gigaclear_watch import parsing

URL = watch.INDEX + "/july"
PAGE_PREFIX = "Terms " * 24


def page(price=24, footer=""):
    return f"<title>Gigaclear July</title><main>{'Terms ' * 24} £{price}</main><footer>{footer}</footer>".encode()


def document(markup, title="Gigaclear July"):
    return f"<title>{title}</title><main>{PAGE_PREFIX}{markup}</main>".encode()


@pytest.fixture
def archive():
    with closing(sqlite3.connect(":memory:")) as db:
        watch.initialise(db)
        yield db


def observe(db, body, url=URL):
    return watch.check(db, url, "index", lambda _: body)[0]


def observations(db):
    return db.execute("""
        SELECT c.status,c.digest,sc.snapshot_id,sc.changed FROM checks c
        LEFT JOIN structural_checks sc ON sc.check_id=c.id ORDER BY c.id
        """).fetchall()


def captured_structures(db):
    result = []
    for (snapshot_id,) in db.execute("SELECT id FROM structural_snapshots ORDER BY id"):
        evidence = watch.read_structural_snapshot(db, snapshot_id)
        assert evidence is not None
        result.append((evidence.snapshot_id, evidence.body, evidence.version_digest))
    return result


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE structural_snapshots SET version_digest='missing' WHERE id=1",
        "UPDATE structural_checks SET check_id=99 WHERE check_id=1",
        "UPDATE structural_checks SET snapshot_id=99 WHERE check_id=1",
    ],
)
def test_foreign_keys_reject_invalid_structural_references(archive, sql):
    assert observe(archive, page()) == "new"
    assert archive.execute("PRAGMA foreign_keys").fetchone() == (1,)
    with (
        pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"),
        archive,
    ):
        archive.execute(sql)
    assert archive.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("operation", ["initialise", "check"])
def test_archive_writes_reject_disabled_foreign_keys_in_transaction(archive, operation):
    archive.execute("PRAGMA foreign_keys=OFF")
    archive.execute("INSERT INTO checks(url,status) VALUES(?, 'error')", (URL,))
    with pytest.raises(sqlite3.ProgrammingError, match="before starting a transaction"):
        if operation == "initialise":
            watch.initialise(archive)
        else:
            observe(archive, page())
    assert archive.in_transaction
    assert archive.execute("PRAGMA foreign_keys").fetchone() == (0,)
    archive.rollback()
    assert observations(archive) == []


def test_content_versions_and_structural_snapshots_retrieve_their_own_evidence(archive):
    original = document('<p>£2<span>9</span></p><a href="/first">Voucher</a>')
    recombined = document('<p>£29</p><a href="/first">Voucher</a>')
    edited = document('<p>£29</p><a href="/second">Voucher</a>')
    assert [observe(archive, body) for body in (original, recombined, edited)] == [
        "new",
        "changed",
        "unchanged",
    ]
    first, second, third = observations(archive)
    assert first[1] != second[1] == third[1]
    assert first[2] == second[2] != third[2]

    captured = [
        row[0] for row in archive.execute("SELECT checked FROM checks ORDER BY id")
    ]
    for check, body, timestamp in zip(
        (first, second), (original, recombined), captured[:2], strict=True
    ):
        evidence = watch.read_content_version(archive, URL, check[1])
        assert evidence == watch.ContentEvidence(
            URL, check[1], timestamp, hashlib.sha256(body).hexdigest(), body
        )

    for check, body, timestamp, digest in (
        (first, original, captured[0], first[1]),
        (third, edited, captured[2], None),
    ):
        evidence = watch.read_structural_snapshot(archive, check[2])
        assert evidence == watch.StructuralEvidence(
            check[2],
            URL,
            watch.STRUCTURAL_VERSION,
            watch.parse_document(URL, body)[3],
            timestamp,
            hashlib.sha256(body).hexdigest(),
            body,
            digest,
        )


def test_evidence_absent_or_missing_body(archive):
    assert watch.read_content_version(archive, URL, "unknown") is None
    assert watch.read_structural_snapshot(archive, 99) is None
    assert observe(archive, page()) == "new"
    _, digest, snapshot_id, _ = observations(archive)[0]
    with archive:
        archive.execute("UPDATE versions SET raw_gzip=NULL")
    with pytest.raises(
        watch.EvidenceError, match="No retained response body for content version"
    ):
        watch.read_content_version(archive, URL, digest)
    with pytest.raises(
        watch.EvidenceError, match="No retained response body for structural snapshot"
    ):
        watch.read_structural_snapshot(archive, snapshot_id)


@pytest.mark.parametrize(
    ("blob", "error"),
    [
        (b"bad gzip", "Invalid gzip response body"),
        (gzip.compress(b"body")[:-2], "Invalid gzip response body"),
        (gzip.compress(b"wrong response"), "Raw SHA-256 mismatch"),
    ],
)
def test_corrupt_evidence_in_both_storage_locations(archive, blob, error):
    assert observe(archive, document('<a href="/first">Voucher</a>')) == "new"
    assert observe(archive, document('<a href="/second">Voucher</a>')) == "unchanged"
    first, second = observations(archive)
    with archive:
        archive.execute("UPDATE versions SET raw_gzip=?", (blob,))
        archive.execute(
            "UPDATE structural_snapshots SET raw_gzip=? WHERE id=?", (blob, second[2])
        )
    with pytest.raises(watch.EvidenceError, match=error):
        watch.read_content_version(archive, URL, first[1])
    for observation in (first, second):
        with pytest.raises(watch.EvidenceError, match=error):
            watch.read_structural_snapshot(archive, observation[2])


def test_structural_evidence_detects_referenced_metadata_mismatch(archive):
    assert observe(archive, page()) == "new"
    snapshot_id = observations(archive)[0][2]
    with archive:
        archive.execute("UPDATE versions SET raw_sha256='incorrect'")
    with pytest.raises(
        watch.EvidenceError, match="referenced content version .* records incorrect"
    ):
        watch.read_structural_snapshot(archive, snapshot_id)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('<a href="/first">Voucher</a>', '<a href="/second">Voucher</a>'),
        (
            '<a href="/one">First</a> <a href="/two">Second</a>',
            '<a href="/two">First</a> <a href="/one">Second</a>',
        ),
        ("<h2>Eligibility</h2>", "<h3>Eligibility</h3>"),
        ("<ul><li>New customers</li></ul>", "<ol><li>New customers</li></ol>"),
        (
            "<ul><li>One</li><li>Two</li></ul>",
            "<ul><li>One<ul><li>Two</li></ul></li></ul>",
        ),
        (
            "<ol><li>First rule</li></ol>",
            '<ol start="3"><li>First rule</li></ol>',
        ),
        (
            "<table><tr><th>Plan</th><td>£24</td></tr></table>",
            "<table><tr><td>Plan</td></tr><tr><td>£24</td></tr></table>",
        ),
        (
            '<table><tr><th scope="row">Plan</th><td>£24</td></tr></table>',
            '<table><tr><th scope="col">Plan</th><td colspan="2" rowspan="3">£24</td></tr></table>',
        ),
        ("<p>One<br>Two</p>", "<p>One</p><p>Two</p>"),
        ("<pre>One\nTwo</pre>", "<pre>One Two</pre>"),
        (
            "<section><h2>New customers</h2><p>£24</p></section><p>£33</p>",
            "<section><h2>New customers</h2></section><p>£24</p><p>£33</p>",
        ),
        ('<h2 id="offers">Terms</h2>', '<h2 id="eligibility">Terms</h2>'),
        ('<a name="offer"></a>', '<a name="price"></a>'),
        ('<a href="#terms">Read terms</a>', '<a href="#eligibility">Read terms</a>'),
    ],
)
def test_structural_only_changes(archive, before, after):
    original, edited = document(before), document(after)
    assert watch.parse(URL, original) == watch.parse(URL, edited)
    assert observe(archive, original) == "new"
    assert observe(archive, edited) == "unchanged"
    first, second = observations(archive)
    assert second == ("unchanged", first[1], 2, 1)
    assert captured_structures(archive) == [(1, original, first[1]), (2, edited, None)]
    assert archive.execute("SELECT COUNT(*) FROM versions").fetchone() == (1,)


def test_identical_cosmetic_and_equivalent_links(archive):
    original = document('<p>Read <a href="/offer?q=1#terms">the offer</a>.</p>')
    decorated = document(
        '<div class="layout"><p style="color: black">Read\n'
        '<a data-track="ad" class="new" href="https://www.gigaclear.com/offer?q=1#terms">'
        " the  offer </a>.</p></div><!-- comment -->"
        '<script>window.event = "tracking";</script><style>p { color: red }</style>'
    )
    # Decorative inline wrappers may split the legacy text into extra lines.
    split_inline = decorated.replace(b"the  offer", b"the <span>offer</span>")
    assert observe(archive, original) == "new"
    assert observe(archive, original) == "unchanged"
    assert observe(archive, decorated) == "unchanged"
    assert observe(archive, split_inline) == "changed"
    results = observations(archive)
    assert [(row[2], row[3]) for row in results] == [(1, None), (1, 0), (1, 0), (1, 0)]
    assert captured_structures(archive) == [(1, original, results[0][1])]


def test_base_url_changes_link_destination(archive):
    relative = document('<a href="conditions">Terms</a>')
    with_base = b'<base href="/offers/">' + relative
    assert observe(archive, relative) == "new"
    assert observe(archive, with_base) == "unchanged"
    assert [row[3] for row in observations(archive)] == [None, 1]


def test_new_fingerprint_algorithm_has_its_own_baseline(archive, monkeypatch):
    body = document('<a href="/first">Voucher</a>')
    assert observe(archive, body) == "new"
    monkeypatch.setattr(parsing, "STRUCTURAL_VERSION", parsing.STRUCTURAL_VERSION + 1)
    assert observe(archive, body) == "unchanged"
    assert observe(archive, body) == "unchanged"
    results = observations(archive)
    assert [(row[2], row[3]) for row in results] == [(1, None), (2, None), (2, 0)]
    assert captured_structures(archive) == [
        (1, body, results[0][1]),
        (2, body, results[0][1]),
    ]


def test_structural_reversions_and_failures(archive, capsys):
    original = document('<a href="/first">Voucher</a>')
    edited = document('<a href="/second">Voucher</a>')

    def download_error(_):
        raise httpx.ReadTimeout("timeout")

    assert observe(archive, original) == "new"
    assert observe(archive, edited) == "unchanged"
    assert watch.check(archive, URL, "index", download_error) == ("error", set())
    assert observe(archive, b"<body>unavailable</body>") == "error"
    assert observe(archive, edited) == "unchanged"
    assert observe(archive, original) == "unchanged"
    assert [(row[2], row[3]) for row in observations(archive)] == [
        (1, None),
        (2, 1),
        (None, None),
        (None, None),
        (2, 0),
        (1, 1),
    ]
    assert [row[1] for row in captured_structures(archive)] == [original, edited]
    assert capsys.readouterr().out.count("(HTML fingerprint changed)") == 2


def test_textual_change_and_different_title_with_seen_main(archive):
    original = document('<a href="/first">Voucher</a>')
    renamed = document('<a href="/second">Voucher</a>', title="Gigaclear August")
    amended = document('<a href="/second">Voucher</a>')
    new_text = document('<a href="/second">Gift card</a>')
    assert [
        observe(archive, body)
        for body in (original, renamed, amended, new_text, original)
    ] == ["new", "changed", "changed", "changed", "changed"]
    results = observations(archive)
    assert [(row[2], row[3]) for row in results] == [
        (1, None),
        (2, 1),
        (3, 1),
        (4, 1),
        (1, 1),
    ]
    assert results[0][1] == results[2][1] == results[4][1]
    assert captured_structures(archive) == [
        (1, original, results[0][1]),
        (2, renamed, results[1][1]),
        (3, amended, None),
        (4, new_text, results[3][1]),
    ]


def test_sitemap_does_not_use_html_parser(archive, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("sitemap parsed as HTML")

    monkeypatch.setattr(parsing, "BeautifulSoup", fail)
    sitemap = f"<urlset><url><loc>{URL}</loc></url></urlset>".encode()
    assert watch.check(archive, watch.SITEMAP, "seed", lambda _: sitemap) == (
        "new",
        {URL},
    )
    assert (
        observe(
            archive,
            sitemap.replace(b"</url>", b"<priority>1</priority></url>"),
            watch.SITEMAP,
        )
        == "unchanged"
    )
    assert captured_structures(archive) == []
    assert archive.execute("SELECT COUNT(*) FROM structural_checks").fetchone() == (0,)


def test_migrate_legacy_archive(tmp_path, capsys):
    with closing(sqlite3.connect(tmp_path / "archive.sqlite3")) as db:
        db.executescript("""
            CREATE TABLE versions(
                url TEXT,digest TEXT,captured TEXT,title TEXT,content TEXT,
                raw_sha256 TEXT,raw_gzip BLOB,PRIMARY KEY(url,digest)
            );
            CREATE TABLE checks(
                id INTEGER PRIMARY KEY,checked TEXT,url TEXT,source TEXT,
                status TEXT,digest TEXT,error TEXT
            );
            """)
        original = document('<a href="/first">Voucher</a>')
        alternative = document('<a href="/third">Gift card</a>')
        second_url = watch.INDEX + "/august"
        with db:
            digests = []
            for url, body, captured in (
                (URL, original, "1"),
                (URL, alternative, "2"),
                (second_url, original, "6"),
            ):
                title, content, _ = watch.parse(url, body)
                digest = hashlib.sha256((title + "\n" + content).encode()).hexdigest()
                digests.append(digest)
                db.execute(
                    "INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
                    (
                        url,
                        digest,
                        captured,
                        title,
                        content,
                        hashlib.sha256(body).hexdigest(),
                        gzip.compress(body),
                    ),
                )
                db.execute(
                    "INSERT INTO checks(checked,url,source,status,digest) VALUES(?,?,?,?,?)",
                    (
                        captured,
                        url,
                        "index",
                        "changed" if captured == "2" else "new",
                        digest,
                    ),
                )
            db.executemany(
                "INSERT INTO checks(checked,url,source,status,digest,error) VALUES(?,?,?,?,?,?)",
                [
                    (
                        "3",
                        URL,
                        "index",
                        "changed",
                        digests[0],
                        None,
                    ),  # Legacy reversion.
                    ("4", URL, "index", "unchanged", digests[0], None),
                    ("5", URL, "index", "error", None, "unavailable"),
                ],
            )
        watch.export(db, tmp_path)
        catalogue = (tmp_path / "catalogue.csv").read_bytes()
        original_versions = db.execute(
            "SELECT * FROM versions ORDER BY rowid"
        ).fetchall()
        original_checks = db.execute("SELECT * FROM checks ORDER BY id").fetchall()
        assert watch.read_content_version(db, URL, digests[0]).body == original
        assert watch.read_structural_snapshot(db, 1) is None
        for _ in range(2):
            watch.initialise(db)
            assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
            assert (
                db.execute("SELECT * FROM versions ORDER BY rowid").fetchall()
                == original_versions
            )
            assert (
                db.execute("SELECT * FROM checks ORDER BY id").fetchall()
                == original_checks
            )
            assert [(row[2], row[3]) for row in observations(db)] == [
                (1, None),
                (2, None),
                (3, None),
                (None, None),
                (None, None),
                (None, None),
            ]
            assert captured_structures(db) == [
                (1, original, digests[0]),
                (2, alternative, digests[1]),
                (3, original, digests[2]),
            ]
        watch.export(db, tmp_path)
        assert (tmp_path / "catalogue.csv").read_bytes() == catalogue
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

        changed = document('<a href="/second">Voucher</a>')
        assert observe(db, changed) == "unchanged"
        assert observations(db)[-1][2:] == (4, None)  # The last good check has no body.
        assert observe(db, original) == "unchanged"
        assert observations(db)[-1][2:] == (1, 1)
        assert observe(db, changed, second_url) == "unchanged"
        assert observations(db)[-1][2:] == (5, 1)  # The last good check saved its body.
        assert {(row[0], row[2]) for row in captured_structures(db)} == {
            (1, digests[0]),
            (2, digests[1]),
            (3, digests[2]),
            (4, None),
            (5, None),
        }
    assert capsys.readouterr().out.count("(HTML fingerprint changed)") == 2


def test_collect_summary_and_catalogue_with_structural_change(tmp_path, capsys):
    index = document(f'<a href="{URL}">July</a>')
    sitemap = f"<urlset><url><loc>{URL}</loc></url></urlset>".encode()
    original = document('<a href="/first">Voucher</a>')
    edited = document('<a href="/second">Voucher</a>')
    responses = {watch.INDEX: index, watch.SITEMAP: sitemap, URL: original}
    archive_path = tmp_path / "archive.sqlite3"
    with closing(sqlite3.connect(archive_path)) as db:
        assert watch.collect(db, tmp_path, responses.__getitem__) == 0
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        capsys.readouterr()
        watch.summary(tmp_path)
        assert capsys.readouterr().out.splitlines()[-5:] == [
            "HTML structural observations: 2",
            "Comparable HTML observations: 0",
            "Baselines or comparison gaps: 2",
            "HTML fingerprint changes: 0",
            "Structural-only changes: 0",
        ]
        responses[URL] = edited
        assert watch.collect(db, tmp_path, responses.__getitem__) == 0
        watch.initialise(db)
        assert db.execute("SELECT COUNT(*) FROM structural_checks").fetchone() == (4,)
        assert db.execute("SELECT COUNT(*) FROM structural_snapshots").fetchone() == (
            3,
        )
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    capsys.readouterr()
    before = archive_path.read_bytes()
    watch.summary(tmp_path)
    assert capsys.readouterr().out.splitlines()[1:] == [
        "New: 0",
        "Changed: 0",
        "Unchanged: 3",
        "Failed: 0",
        "HTML structural observations: 2",
        "Comparable HTML observations: 2",
        "Baselines or comparison gaps: 0",
        "HTML fingerprint changes: 1",
        "Structural-only changes: 1",
    ]
    assert archive_path.read_bytes() == before
    with (tmp_path / "catalogue.csv").open(newline="", encoding="utf-8") as csv_file:
        reader = csv.DictReader(csv_file)
        assert reader.fieldnames == [
            "url",
            "discovered_via",
            "last_check_utc",
            "status",
            "title",
            "last_good_capture_utc",
            "versions",
            "raw_sha256",
            "error",
        ]
        terms = next(row for row in reader if row["url"] == URL)
    assert terms["status"] == "unchanged"
    assert terms["versions"] == "1"
    assert terms["raw_sha256"] == hashlib.sha256(original).hexdigest()


@pytest.mark.parametrize(
    "scenario", ["ordinary", "historical gap", "fingerprint upgrade"]
)
def test_summary_comparability_across_collections(
    tmp_path, capsys, monkeypatch, scenario
):
    responses = {
        watch.INDEX: document(f'<a href="{URL}">July</a>'),
        watch.SITEMAP: f"<urlset><url><loc>{URL}</loc></url></urlset>".encode(),
        URL: page(),
    }
    with closing(sqlite3.connect(tmp_path / "archive.sqlite3")) as db:
        assert watch.collect(db, tmp_path, responses.__getitem__) == 0
        if scenario == "historical gap":
            # A legacy check with a known content digest and no retained response.
            with db:
                db.execute(
                    """
                    INSERT INTO checks(url,source,status,digest)
                    SELECT url,source,'unchanged',digest FROM checks WHERE url=? ORDER BY id DESC LIMIT 1
                    """,
                    (URL,),
                )
        elif scenario == "fingerprint upgrade":
            monkeypatch.setattr(
                parsing, "STRUCTURAL_VERSION", parsing.STRUCTURAL_VERSION + 1
            )
        responses[URL] = page(25)
        assert watch.collect(db, tmp_path, responses.__getitem__) == 0

    comparable, changes = {
        "ordinary": (2, 1),
        "historical gap": (1, 0),
        "fingerprint upgrade": (0, 0),
    }[scenario]
    capsys.readouterr()
    watch.summary(tmp_path)
    assert capsys.readouterr().out.splitlines()[1:] == [
        "New: 0",
        "Changed: 1",
        "Unchanged: 2",
        "Failed: 0",
        "HTML structural observations: 2",
        f"Comparable HTML observations: {comparable}",
        f"Baselines or comparison gaps: {2 - comparable}",
        f"HTML fingerprint changes: {changes}",
        "Structural-only changes: 0",
    ]


def test_discovery():
    body = (
        b'<urlset xmlns="https://example.org"><url><loc>'
        + URL.encode()
        + b"</loc></url></urlset>"
    )
    assert watch.parse(watch.SITEMAP, body)[2] == {URL}
    index = page().replace(
        b"</main>",
        b'<a href="/residential-terms-conditions/july?ref=test">Test</a></main>',
    )
    assert watch.parse(watch.INDEX, index)[2] == {URL}


@pytest.mark.parametrize(
    "link",
    [
        "https://example.org/residential-terms-conditions/a",
        "//evil.example/x",
        watch.INDEX,
        "/legal/foo",
        "/residential-terms-conditions/../x",
    ],
)
def test_off_scope(link):
    assert watch.canonical(link) is None


def test_history():
    db = sqlite3.connect(":memory:")
    watch.initialise(db)

    def ingest(body):
        return watch.check(db, URL, "index", lambda url: body)[0]

    assert ingest(page()) == "new"
    assert ingest(page(footer="menu changed")) == "unchanged"
    assert ingest(page(25)) == "changed"
    assert ingest(b"<body>down</body>") == "error"
    assert ingest(page()) == "changed"
    rows = db.execute("select raw_gzip from versions").fetchall()
    assert {gzip.decompress(row[0]) for row in rows} == {page(), page(25)}
    assert db.execute("select count(*) from checks").fetchone() == (5,)


def test_partial(tmp_path):
    db = sqlite3.connect(":memory:")

    def download(url):
        if url == watch.INDEX:
            raise httpx.ReadTimeout("timeout")
        if url == watch.SITEMAP:
            return f"<urlset><url><loc>{URL}</loc></url></urlset>".encode()
        return page()

    assert watch.collect(db, tmp_path, download) == 1
    assert URL in (tmp_path / "catalogue.csv").read_text()


def test_empty_index():
    with pytest.raises(ValueError):
        watch.parse(watch.INDEX, page())


@pytest.mark.parametrize("legacy", [False, True])
def test_summary_counts_latest_checks(tmp_path, capsys, legacy):
    directory = tmp_path / "archive #1"
    directory.mkdir()
    archive = directory / "archive.sqlite3"
    with closing(sqlite3.connect(archive)) as db, db:
        watch.initialise(db)
        if legacy:
            db.execute("DROP TABLE structural_checks")
            db.execute("DROP TABLE structural_snapshots")
        db.executemany(
            "INSERT INTO checks(url,source,status) VALUES(?,?,?)",
            [
                (watch.INDEX, "seed", "new"),
                (watch.SITEMAP, "seed", "new"),
                (URL, "sitemap", "new"),
                (watch.INDEX + "/withdrawn", "sitemap", "new"),
                (watch.INDEX, "seed", "error"),
                (watch.SITEMAP, "seed", "changed"),
                (URL, "sitemap", "unchanged"),
                (watch.INDEX + "/august", "sitemap", "new"),
                (watch.INDEX + "/september", "sitemap", "error"),
            ],
        )

    before = archive.read_bytes()
    watch.summary(directory)

    assert capsys.readouterr().out.splitlines()[1:] == [
        "New: 1",
        "Changed: 1",
        "Unchanged: 1",
        "Failed: 2",
    ]
    assert archive.read_bytes() == before
    assert list(directory.iterdir()) == [archive]


def test_summary_missing_archive(tmp_path, monkeypatch, capsys):
    directory = tmp_path / "missing"
    monkeypatch.setattr(
        sys, "argv", ["watch.py", "--data", str(directory), "--summary"]
    )

    assert watch.main() == 0
    assert "No archive found" in capsys.readouterr().out
    assert not directory.exists()


@pytest.mark.parametrize("initialised", [False, True])
def test_summary_empty_archive(tmp_path, capsys, initialised):
    with closing(sqlite3.connect(tmp_path / "archive.sqlite3")) as db:
        if initialised:
            watch.initialise(db)

    watch.summary(tmp_path)

    assert "No collection checks recorded" in capsys.readouterr().out
