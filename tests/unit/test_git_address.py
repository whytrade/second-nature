"""A pasted repository address, checked strictly: https://, ssh:// or scp-like only."""

from __future__ import annotations

import pytest

from backend.git_sources import MAX_ADDRESS, Address, AddressRejected, parse_address


@pytest.mark.parametrize(
    ("raw", "url", "name"),
    [
        ("https://example.com/team/notes.git", "https://example.com/team/notes.git", "notes"),
        ("  https://example.com/team/notes\n", "https://example.com/team/notes", "notes"),
        ("HTTPS://Example.COM/team/notes", "https://example.com/team/notes", "notes"),
        ("https://example.com:8443/scm/a/b.git", "https://example.com:8443/scm/a/b.git", "b"),
        ("https://example.com/org/project/_git/my%20repo", "https://example.com/org/project/_git/my%20repo",
         "my repo"),
        ("ssh://git@example.com/team/notes.git", "ssh://git@example.com/team/notes.git", "notes"),
        ("ssh://example.com:2222/srv/notes.git/", "ssh://example.com:2222/srv/notes.git/", "notes"),
        ("git@example.com:team/notes.git", "git@example.com:team/notes.git", "notes"),
        ("work-alias:team/notes", "work-alias:team/notes", "notes"),
        ("git@example.com:/srv/repos/notes.git", "git@example.com:/srv/repos/notes.git", "notes"),
    ],
)  # fmt: skip
def test_accepted(raw, url, name):
    a = parse_address(raw)
    assert (a.url, a.name, a.local) == (url, name, False)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "-uhttps://example.com/x",
        "--upload-pack=touch /tmp/x",
        "file:///etc",
        "file://localhost/srv/repo",
        "/srv/repo.git",
        "./repo",
        "../repo",
        "~/repo",
        "C:\\repos\\notes",
        "C:/repos/notes",
        "\\\\server\\share\\repo",
        "ext::sh -c touch% /tmp/pwned",
        "ext::ssh",
        "fd::17",
        "example.com::team/notes",
        "http://example.com/team/notes.git",
        "git://example.com/team/notes.git",
        "ftp://example.com/team/notes.git",
        "git+ssh://example.com/team/notes.git",
        "https://user:secret@example.com/team/notes.git",
        "https://token@example.com/team/notes.git",
        "ssh://git:secret@example.com/team/notes.git",
        "git:secret@example.com:team/notes.git",
        "https://example.com/team/no tes",
        "https://example.com/team/notes\n.git",
        "https://example.com/te\x00am/notes",
        "https://example.com/team/\x7fnotes",
        "https://example.com/team/notes%0a",
        "https://example.com/team/notes%zz",
        "https://example.com/",
        "https://example.com",
        "https://example.com:99999/team/notes",
        "ssh://-oProxyCommand=touch%20x/team/notes",
        "ssh://example.com",
        "git@example.com:-team/notes",
        "git@example.com:",
        "-git@example.com:team/notes",
        "https://example.com/team/notes?x=1",
        "https://example.com/team/notes#readme",
        "notes",
        "a/b:c",
        "https://" + "a" * MAX_ADDRESS + ".com/x",
    ],
)
def test_refused(raw):
    with pytest.raises(AddressRejected):
        parse_address(raw)


def test_not_a_string_is_refused():
    with pytest.raises(AddressRejected):
        parse_address(None)


def test_only_the_test_seam_makes_a_local_repository(tmp_path):
    a = Address.local_repository(tmp_path / "notes.git")
    assert a.local and a.url.startswith("file://") and a.name == "notes"
    with pytest.raises(AddressRejected):
        parse_address(a.url)
    with pytest.raises(AddressRejected):
        parse_address(str(tmp_path / "notes.git"))


def test_refusals_say_what_to_paste():
    with pytest.raises(AddressRejected, match="https:// or ssh"):
        parse_address("file:///etc")
    with pytest.raises(AddressRejected, match="sign-in"):
        parse_address("https://me:pw@example.com/a/b")
