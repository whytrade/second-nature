"""Smart drop, the server half: repository addresses found in pasted or dragged
text, a repository's web page turned into its address, and a dropped repository
folder's remote read from its git config. A sign-in never survives. No database,
no network."""

from __future__ import annotations

import pytest

from backend.git_sources import MAX_FOUND, addresses_in, as_address, remote_of, remotes_of, repo_key


@pytest.mark.parametrize(
    ("raw", "url"),
    [
        ("https://example.com/team/notes", "https://example.com/team/notes"),
        ("https://example.com/team/notes.git", "https://example.com/team/notes.git"),
        ("https://example.com/team/notes/", "https://example.com/team/notes"),
        ("https://example.com/team/notes/tree/main/src", "https://example.com/team/notes"),
        ("https://example.com/team/notes/blob/main/README.md#L4", "https://example.com/team/notes"),
        ("https://example.com/team/notes/pull/12/files", "https://example.com/team/notes"),
        ("https://example.com/team/notes?tab=readme", "https://example.com/team/notes"),
        ("https://example.com/group/sub/notes/-/tree/main", "https://example.com/group/sub/notes"),
        ("https://example.com/group/sub/notes", "https://example.com/group/sub/notes"),
        ("https://example.com/scm/a/b.git/info", "https://example.com/scm/a/b.git"),
        ("<https://example.com/team/notes>", "https://example.com/team/notes"),
        ("(https://example.com/team/notes).", "https://example.com/team/notes"),
        ('"https://example.com/team/notes",', "https://example.com/team/notes"),
        ("https://me:tok3n@example.com/team/notes", "https://example.com/team/notes"),
        ("https://tok3n@example.com/team/notes", "https://example.com/team/notes"),
        ("git@example.com:team/notes.git", "git@example.com:team/notes.git"),
        ("git@example.com:team/notes", "git@example.com:team/notes"),
        ("alias:team/notes.git", "alias:team/notes.git"),
        ("ssh://git@example.com/team/notes.git", "ssh://git@example.com/team/notes.git"),
        ("ssh://me:pw@example.com/team/notes.git", "ssh://example.com/team/notes.git"),
    ],
)  # fmt: skip
def test_a_token_becomes_its_address(raw, url):
    a = as_address(raw)
    assert a is not None and a.url == url
    assert "tok3n" not in a.url and "pw@" not in a.url


@pytest.mark.parametrize(
    "raw",
    [
        "", "hello", "Note:", "10:30", "work:stuff", "me@example.com", "me@example.com:hello",
        "https://example.com", "https://example.com/", "https://example.com/team",
        "http://example.com/team/notes", "file:///srv/notes", "/srv/notes.git", "~/notes",
        "ext::sh -c x", "--upload-pack=x", "ftp://example.com/a/b", "https://exa mple.com/a/b",
    ],
)  # fmt: skip
def test_words_and_other_things_are_not_addresses(raw):
    assert as_address(raw) is None


def test_pasted_text_splits_on_commas_spaces_and_lines_once_each():
    text = """
    https://example.com/team/notes, https://example.com/team/site/tree/main
    git@example.com:team/notes.git ; https://example.com/team/notes/  and some words
    - https://example.com/team/api
    [docs](https://example.com/team/docs)
    | name | https://example.com/team/cli.git |
    """
    got = [a.url for a in addresses_in(text)]
    assert got == [
        "https://example.com/team/notes", "https://example.com/team/site",
        "https://example.com/team/api", "https://example.com/team/docs",
        "https://example.com/team/cli.git",
    ]  # fmt: skip
    assert [a.name for a in addresses_in("https://example.com/team/site/tree/main")] == ["site"]


def test_text_with_no_address_finds_nothing_and_a_long_list_is_capped():
    assert addresses_in("We make short video courses: one a week, 10:30 on Mondays.") == []
    assert addresses_in(None) == []
    many = "\n".join(f"https://example.com/team/r{i}" for i in range(MAX_FOUND + 5))
    assert len(addresses_in(many)) == MAX_FOUND


def test_one_repository_whatever_form_its_address_takes():
    keys = {repo_key(u) for u in (
        "https://example.com/team/notes", "https://Example.com/team/notes.git",
        "git@example.com:team/notes.git", "ssh://git@example.com:22/team/notes/",
        "https://me:tok@example.com/team/notes",
    )}  # fmt: skip
    assert keys == {"example.com/team/notes"}
    assert repo_key("https://example.com/team/other") != repo_key("https://example.com/team/notes")


CONFIG = """[core]
\trepositoryformatversion = 0
\tbare = false
[http "https://example.com/"]
\textraheader = AUTHORIZATION: basic c2VjcmV0
[remote "upstream"]
\turl = https://example.com/them/notes.git
\tfetch = +refs/heads/*:refs/remotes/upstream/*
[remote "origin"]
\turl = "https://me:s3cret@example.com/me/notes.git" ; the fork
\tfetch = +refs/heads/*:refs/remotes/origin/*
[branch "main"]
\tremote = origin
\tmerge = refs/heads/main
"""


def test_a_repository_folder_names_its_origin_without_the_sign_in():
    assert remotes_of(CONFIG) == [("upstream", "https://example.com/them/notes.git"),
                                  ("origin", "https://me:s3cret@example.com/me/notes.git")]  # fmt: skip
    a = remote_of(CONFIG)
    assert a is not None and a.url == "https://example.com/me/notes.git" and a.name == "notes"
    assert "s3cret" not in a.url and "c2VjcmV0" not in a.url


@pytest.mark.parametrize(
    ("config", "url"),
    [
        ('[remote "fork"]\n  url = git@example.com:me/site.git\n', "git@example.com:me/site.git"),
        ("[remote.origin]\nurl = alias:me/site\n", "alias:me/site"),  # the old form; an ssh alias
        ('[Remote "origin"]\n\tURL=ssh://git@example.com/me/site.git\n', "ssh://git@example.com/me/site.git"),
    ],
)  # fmt: skip
def test_other_remote_forms(config, url):
    a = remote_of(config)
    assert a is not None and a.url == url


@pytest.mark.parametrize(
    "config",
    [
        "", "[core]\n\tbare = false\n", '[remote "origin"]\n\tfetch = +refs/heads/*\n',
        '[remote "origin"]\n\turl = /srv/git/notes.git\n',
        '[remote "origin"]\n\turl = file:///srv/git/notes.git\n',
        '[remote "origin"]\n\turl = http://example.com/me/notes.git\n',
        '[remote "origin"]\n\turl = ext::sh -c touch% /tmp/x\n',
    ],
)  # fmt: skip
def test_no_remote_this_host_can_pull(config):
    assert remote_of(config) is None
