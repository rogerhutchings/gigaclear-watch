import gzip
import sqlite3
import sys
from contextlib import closing

import httpx
import pytest

import watch

URL = watch.INDEX + "/july"


def page(price=24, footer=""):
    return f"<title>Gigaclear July</title><main>{'Terms ' * 24} £{price}</main><footer>{footer}</footer>".encode()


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


def test_summary_counts_latest_checks(tmp_path, capsys):
    directory = tmp_path / "archive #1"
    directory.mkdir()
    archive = directory / "archive.sqlite3"
    with closing(sqlite3.connect(archive)) as db, db:
        watch.initialise(db)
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
