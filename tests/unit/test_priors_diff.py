"""The one delta/``edited`` definition: set semantics, reorder ≠ edit."""

from __future__ import annotations

from backend.priors import diff


def plan(*tasks, milestone="Media"):
    return {"milestones": [{"name": milestone, "tasks": list(tasks)}]}


def transcode(title="Shrink clip", height=1080, **extra):
    return {
        "title": title,
        "kind": "ops",
        "spec": {"tool": "media.transcode", "args": {"input": "a.mp4", "height": height, **extra}},
    }


def note(title):
    return {"title": title, "kind": "chore", "description": "x"}


def test_unchanged_and_none_are_not_edits():
    p = plan(transcode())
    assert diff.compute(p, None) == (False, {})
    assert diff.compute(p, p) == (False, {})


def test_reordering_is_not_an_edit():
    a = plan(transcode(), note("Write notes"), note("Send recap"))
    b = plan(note("Send recap"), transcode(), note("Write notes"))
    assert diff.compute(a, b) == (False, {})
    # scalar lists too, and dict key order
    assert diff.compute({"tags": ["a", "b", "c"]}, {"tags": ["c", "a", "b"]}) == (False, {})
    assert diff.compute({"x": 1, "y": 2}, {"y": 2, "x": 1}) == (False, {})


def test_nested_reorder_inside_a_matched_item_is_not_an_edit():
    a = {"milestones": [{"name": "M", "tasks": [note("A"), note("B")]}, {"name": "N", "tasks": []}]}
    b = {"milestones": [{"name": "N", "tasks": []}, {"name": "M", "tasks": [note("B"), note("A")]}]}
    assert diff.compute(a, b) == (False, {})


def test_arg_change_is_one_atomic_change_with_a_task_path():
    edited, delta = diff.compute(plan(transcode()), plan(transcode(height=720)))
    assert edited
    path = "milestones[Media].tasks[Shrink clip].spec.args.height"
    assert delta[path] == {"from": 1080, "to": 720}
    assert path.endswith("tasks[Shrink clip].spec.args.height")
    assert delta["milestones"] == {"changed": ["Media"]}
    assert delta["milestones[Media].tasks"] == {"changed": ["Shrink clip"]}
    atoms = diff.atomic_changes(delta)
    assert atoms == [{"path": path, "op": "changed", "from": 1080, "to": 720}]


def test_scalars_changed_keys_only():
    edited, delta = diff.compute({"a": 1, "b": "x", "c": None}, {"a": 1, "b": "y"})
    assert edited and delta == {"b": {"from": "x", "to": "y"}}
    # missing vs null is not a change; int vs integral float is not a change
    assert diff.compute({"a": None, "n": 720}, {"n": 720.0}) == (False, {})
    # bool vs int is a change
    assert diff.compute({"a": True}, {"a": 1})[0] is True


def test_lists_added_removed():
    a = plan(transcode(), note("Write notes"))
    b = plan(transcode(), note("Send recap"))
    edited, delta = diff.compute(a, b)
    assert edited
    entry = delta["milestones[Media].tasks"]
    assert entry["added"] == [note("Send recap")]
    assert entry["removed"] == [note("Write notes")]
    ops = sorted(c["op"] for c in diff.atomic_changes(delta))
    assert ops == ["added", "removed"]


def test_stable_key_precedence_and_duplicates():
    assert diff.item_key({"id": "7", "title": "T"}) == "7"
    assert diff.item_key({"key": "k", "name": "n"}) == "k"
    assert diff.item_key({"name": "n"}) == "n"
    assert diff.item_key({"x": 1}) == '{"x":1}'
    assert list(diff.keyed([{"title": "A"}, {"title": "A"}])) == ["A", "A#2"]


def test_tool_arg_walk_matches_delta_paths():
    p = plan(transcode())
    args = diff.tool_args(p)
    path = "milestones[Media].tasks[Shrink clip].spec.args.height"
    assert args[path] == ("media.transcode", "height", 1080)
    _, delta = diff.compute(p, plan(transcode(height=720)))
    assert path in delta
    # a bare spec payload works too
    assert diff.tool_args({"tool": "media.probe", "args": {"input": "a"}}) == {
        "args.input": ("media.probe", "input", "a")
    }


def test_normalize_path_and_brackets_in_keys():
    assert diff.normalize_path("milestones[A].tasks[B].spec.args.height") == (
        "milestones[].tasks[].spec.args.height"
    )
    p = diff.index("tasks", "odd]key")
    assert diff.normalize_path(p + ".title") == "tasks[].title"


def test_canonical_is_stable():
    assert diff.canonical({"b": 1, "a": [1.0, "x"]}) == '{"a":[1,"x"],"b":1}'


def test_swapping_same_titled_items_is_not_an_edit():
    """Review finding: duplicate-key items compared positionally, so swapping
    two same-titled tasks read as two edits."""
    a = plan(transcode("Shrink", 1080), transcode("Shrink", 480))
    b = plan(transcode("Shrink", 480), transcode("Shrink", 1080))
    assert diff.compute(a, b) == (False, {})


def test_editing_one_of_two_same_titled_items_is_one_change():
    a = plan(transcode("Shrink", 1080), transcode("Shrink", 480))
    b = plan(transcode("Shrink", 720), transcode("Shrink", 480))
    edited, delta = diff.compute(a, b)
    assert edited
    changes = diff.atomic_changes(delta)
    assert [(c["from"], c["to"]) for c in changes] == [(1080, 720)]


def test_duplicate_added_and_removed():
    a = plan(note("Same"))
    b = plan(note("Same"), note("Same"))
    _, delta = diff.compute(a, b)
    assert delta["milestones[Media].tasks"] == {"added": [note("Same")]}
    _, delta = diff.compute(b, a)
    assert delta["milestones[Media].tasks"] == {"removed": [note("Same")]}
