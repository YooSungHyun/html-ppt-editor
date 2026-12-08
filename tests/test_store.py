import threading

import pytest

from html_ppt_editor.store import Busy, NotFound, Store, StoreError

TEXT = "<!doctype html><body><h1>제목</h1><p>본문</p></body>\r\n"


def _doc(tmp_path):
    store = Store(tmp_path)
    meta = store.create(
        name="덱.html",
        kind="html",
        main="덱.html",
        encoding="utf-8",
        bom=False,
        text=TEXT,
        original=TEXT.encode(),
    )
    return store, meta["id"]


def _set(old, new):
    def change(text):
        return text.replace(old, new), [f"{old} → {new}"]

    return change


def test_create_open_list_and_reopen_from_disk(tmp_path):
    store, doc = _doc(tmp_path)
    assert store.current(doc) == TEXT  # CRLF kept
    assert store.version(store.get(doc)) == 0
    again = Store(tmp_path)  # a restarted server reads the same folder
    assert [m["id"] for m in again.listing()] == [doc]
    assert again.current(doc) == TEXT and again.get(doc)["name"] == "덱.html"


def test_commit_writes_versions_and_unchanged_text_makes_none(tmp_path):
    store, doc = _doc(tmp_path)
    meta, said, changed = store.commit(doc, _set("제목", "새 제목"), "user")
    assert changed and store.version(meta) == 1 and store.current(doc) == TEXT.replace("제목", "새 제목")
    meta, said, changed = store.commit(doc, lambda t: (t, []), "ai", turn=1)
    assert not changed and store.version(meta) == 1


def test_a_failing_change_changes_nothing(tmp_path):
    store, doc = _doc(tmp_path)

    def broken(text):
        raise ValueError("no")

    with pytest.raises(ValueError):
        store.commit(doc, broken, "ai", turn=1)
    assert store.current(doc) == TEXT and store.get(doc)["head"] == 0


def test_undo_takes_back_a_whole_claude_turn_and_one_person_edit(tmp_path):
    store, doc = _doc(tmp_path)
    store.commit(doc, _set("제목", "A"), "user")  # v1 person
    store.commit(doc, _set("본문", "B"), "ai", turn=1)  # v2 Claude turn 1
    store.commit(doc, _set("A", "C"), "ai", turn=1)  # v3 Claude turn 1
    store.commit(doc, _set("B", "D"), "ai", turn=2)  # v4 Claude turn 2
    v = [store.version_text(doc, n) for n in range(5)]
    assert store.version(store.move(doc, "undo")) == 3  # turn 2
    assert store.version(store.move(doc, "undo")) == 1  # all of turn 1
    assert store.current(doc) == v[1]
    assert store.version(store.move(doc, "undo")) == 0  # the person's edit
    with pytest.raises(StoreError):
        store.move(doc, "undo")
    assert store.version(store.move(doc, "redo")) == 1
    assert store.version(store.move(doc, "redo")) == 3  # all of turn 1 again
    assert store.current(doc) == v[3]
    kinds = [e["type"] for e in store.events(doc)]
    assert kinds == ["undo", "undo", "undo", "redo", "redo"]
    assert store.events(doc)[1]["whose"] == "Claude"


def test_a_new_change_after_undo_drops_redo(tmp_path):
    store, doc = _doc(tmp_path)
    store.commit(doc, _set("제목", "A"), "user")
    store.move(doc, "undo")
    meta, _, _ = store.commit(doc, _set("본문", "B"), "user")
    assert not store.can(meta)["redo"] and store.version(meta) == 2
    assert not (store.dir(doc) / "versions" / "1.html").exists()


def test_undo_is_refused_while_a_turn_runs_but_edits_are_queued_by_the_lock(tmp_path):
    store, doc = _doc(tmp_path)
    store.commit(doc, _set("제목", "A"), "user")
    store.patch(doc, status="running")
    with pytest.raises(Busy):
        store.move(doc, "undo")
    with pytest.raises(Busy):
        store.delete(doc)
    # a person's edit and Claude's edit at the same time: both land, one after the other
    threads = [
        threading.Thread(target=store.commit, args=(doc, _set("A", "A1"), "user")),
        threading.Thread(target=store.commit, args=(doc, _set("본문", "B1"), "ai", 1)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert store.current(doc) == TEXT.replace("제목", "A1").replace("본문", "B1")
    assert store.version(store.get(doc)) == 3


def test_events_numbered_and_read_after(tmp_path):
    store, doc = _doc(tmp_path)
    for i in range(3):
        store.append_event(doc, {"type": "user", "text": f"요청 {i}"})
    assert [e["n"] for e in store.events(doc)] == [1, 2, 3]
    assert [e["text"] for e in store.events(doc, after=2)] == ["요청 2"]


def test_two_documents_stay_apart(tmp_path):
    store, a = _doc(tmp_path)
    b = store.create(
        name="b.html",
        kind="html",
        main="b.html",
        encoding="utf-8",
        bom=False,
        text="<p>b</p>",
        original=b"<p>b</p>",
    )["id"]
    store.commit(a, _set("제목", "A"), "user")
    store.append_event(a, {"type": "user", "text": "a"})
    assert store.current(b) == "<p>b</p>" and store.events(b) == [] and store.version(store.get(b)) == 0


def test_recover_marks_running_turns_stopped(tmp_path):
    store, doc = _doc(tmp_path)
    store.patch(doc, status="running")
    assert Store(tmp_path).recover() == [doc]
    assert store.get(doc)["status"] == "stopped" and store.events(doc)[-1]["type"] == "stopped"


def test_unknown_or_malformed_ids_are_not_found(tmp_path):
    store, _ = _doc(tmp_path)
    for bad in ["../etc", "20260101-000000-zzzzzz", "", "20260101-000000-abcdef"]:
        with pytest.raises(NotFound):
            store.get(bad)
