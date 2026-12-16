import json

from desktop_helpers import KEY, claimed, make_arrival

from drop.agent.model import DeliveryResult
from drop.common.ids import new_id
from drop.common.names import Rename
from drop.desktop import recent


def test_keeps_newest_20(tmp_path):
    path = tmp_path / "agent" / "recent.json"
    arrivals = [make_arrival() for _ in range(25)]
    for arrival in arrivals:
        recent.record(path, arrival)
    kept = recent.read(path)
    assert kept == list(reversed(arrivals))[:20]
    assert [p.name for p in path.parent.iterdir()] == ["recent.json"]  # no temporary file left
    recent.record(path, kept[5])  # the same delivery again moves to the front, once
    again = recent.read(path)
    assert again[0] == kept[5] and len(again) == 20 and again.count(kept[5]) == 1


def test_damaged_file_reads_empty(tmp_path):
    path = tmp_path / "recent.json"
    assert recent.read(path) == []
    for damaged in (b"", b"{", b"[]", b"\xff\xfe", b'{"arrivals": 3}', b"null"):
        path.write_bytes(damaged)
        assert recent.read(path) == []
    good = make_arrival()
    bad = [{**good.as_json(), "key": "x"}, {**good.as_json(), "delivery": "../x"},
           {**good.as_json(), "mode": "run"}, {**good.as_json(), "placed": "a"},
           {**good.as_json(), "root": "Not An Alias"}, {**good.as_json(), "label": "x" * 201},
           {**good.as_json(), "extra": 1}, "text", None]
    path.write_text(json.dumps({"arrivals": [*bad, good.as_json()]}), encoding="utf-8")
    assert recent.read(path) == [good]
    recent.record(path, make_arrival())  # a damaged file is replaced, not a reason to fail
    assert len(recent.read(path)) == 2


def test_find_needs_matching_key(tmp_path):
    path = tmp_path / "recent.json"
    arrival = make_arrival()
    recent.record(path, arrival)
    assert recent.find(path, arrival.delivery, KEY) == arrival
    assert recent.find(path, arrival.delivery, "f" * 32) is None
    assert recent.find(path, arrival.delivery, "") is None
    assert recent.find(path, new_id(), KEY) is None
    assert recent.find(tmp_path / "missing.json", arrival.delivery, KEY) is None


def test_arrival_for_a_delivery_cleans_label_and_sender():
    c = claimed(title="", sender="Ph\u202eone\x1b", entries=[
        {"path": "folder\u202e/a.txt", "type": "file", "size": 1}])
    result = DeliveryResult("/x", ["sub/folder"], [Rename("folder", "folder (1)")])
    a = recent.arrival_for(c, result)
    assert (a.delivery, a.item, a.kind, a.mode, a.root) == \
        (c.delivery["id"], c.item["id"], "file", "folder", "inbox")
    assert a.placed == ("sub/folder",) and a.renamed is True
    assert (a.label, a.sender) == ("folder", "Phone")
    assert len(a.key) == 32 and a.key != recent.arrival_for(c, result).key
    text = recent.arrival_for(claimed(mode="notify", kind="text", text="t" * 500, sender=""), None)
    assert (text.root, text.placed, text.renamed, text.sender) == (None, (), False, "")
    assert len(text.label) == 200 and text.label.endswith("\u2026")
    assert recent.arrival_for(claimed(title="Notes"), None).label == "Notes"


def test_record_retries_a_held_file(tmp_path, monkeypatch):
    import os

    path = tmp_path / "recent.json"
    real_replace, failures, sleeps = os.replace, [2], []

    def held(src, dst):
        if failures[0] > 0:
            failures[0] -= 1
            raise PermissionError("held by a reader")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", held)
    arrival = make_arrival()
    recent.record(path, arrival, sleep=sleeps.append)
    assert recent.read(path) == [arrival] and sleeps == [recent.RECORD_WAIT_S] * 2
    failures[0] = 10 ** 6
    with __import__("pytest").raises(PermissionError):
        recent.record(path, make_arrival(), sleep=sleeps.append)
    assert len(sleeps) == 2 + recent.RECORD_TRIES - 1
    assert recent.read(path) == [arrival]
    assert [p.name for p in tmp_path.iterdir()] == ["recent.json"]
