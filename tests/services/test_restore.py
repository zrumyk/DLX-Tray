"""Restore a backup at a start, undo it, and lose nothing whenever the app ends."""

import errno
import json
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any

import pytest

from dlx_tray.core.models import GlossaryEntry, Language
from dlx_tray.services import backup, restore
from dlx_tray.services.backup import (
    GLOSSARIES,
    HISTORY,
    SETTINGS,
    BackupCancelledError,
    DamagedBackupError,
)
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.services.history import HistoryStore, SavedStore
from dlx_tray.services.restore import Added, MixedDataError
from tests.services.test_backup import entry, fill

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


class Profiles:
    """The present profile, and a backup of another one."""

    def __init__(self, folder: Path) -> None:
        self.here = folder / "here"
        self.other = folder / "other"
        self.copy = folder / "copy.dlxbackup"
        fill(
            self.here,
            history=(entry("eins", 1), entry("drei", 3)),
            saved=(entry("vier", 4),),
            glossaries={"Reise": "вокзал", "Seefahrt": "порт"},
            settings={"theme": "light", "window_geometry": "00ff", "history_limit": 4},
        )
        # Other numbers than here, because one glossary is gone.
        numbers = fill(
            self.other,
            history=(entry("zwei", 2), entry("drei", 3), entry("neun", 9)),
            saved=(entry("vier", 5), entry("fünf", 5)),
            glossaries={"Leer": "x", "Seefahrt": "гавань", "Bahn": "потяг", "Reise": "вокзал"},
        )
        GlossaryStore(self.other / GLOSSARIES).delete(numbers["Leer"])
        (self.other / SETTINGS).write_text(
            json.dumps(
                {
                    "theme": "dark",
                    "window_geometry": "aa",
                    "chosen_glossaries": [numbers["Bahn"], numbers["Leer"]],
                }
            )
        )
        self.make()

    def make(self, *, with_history: bool = True) -> None:
        backup.create(self.other, self.copy, version="4.7.0", with_history=with_history)

    def restore(self, mode: Any, *, limit: int = 500) -> None:
        restore.stage(self.here, self.copy, mode, history_limit=limit)
        restore.carry_out(self.here, now=NOW)

    def state(self) -> dict[str, object]:
        """Everything that the user can see."""
        settings = json.loads((self.here / SETTINGS).read_text())
        return {
            "history": [item.source_text for item in backup.read_history(self.here / HISTORY)],
            "saved": [item.source_text for item in backup.read_saved(self.here / HISTORY)],
            "glossaries": {
                item.glossary.name: sorted(term.target_term for term in item.entries)
                for item in backup.read_glossaries(self.here / GLOSSARIES)
            },
            "settings": settings,
        }


@pytest.fixture
def profiles(tmp_path: Path) -> Profiles:
    return Profiles(tmp_path)


def test_a_start_without_a_restore_changes_nothing(profiles: Profiles) -> None:
    before = sorted(profiles.here.iterdir())
    restore.carry_out(profiles.here)
    assert sorted(profiles.here.iterdir()) == before
    assert restore.last_result(profiles.here) is None
    assert restore.take_failure(profiles.here) is None


def test_a_merge_adds_only_what_is_missing(profiles: Profiles) -> None:
    before = profiles.state()
    restore.stage(profiles.here, profiles.copy, "merge", history_limit=500)
    # Nothing happens before the next start, and the app can still write.
    assert profiles.state() == before
    HistoryStore(profiles.here / HISTORY, 500).add(
        source_lang=Language.DE,
        target_lang=Language.UK,
        source_text="spät",
        target_text="пізно",
        provider="DLX",
    )
    restore.carry_out(profiles.here, now=NOW)
    state = profiles.state()
    # In the order of the time, and an equal entry once.
    assert state["history"] == ["eins", "zwei", "drei", "neun", "spät"]
    assert state["saved"] == ["vier", "fünf"]
    assert state["glossaries"] == {
        "Reise": ["вокзал", "потяг"],
        "Seefahrt": ["порт", "потяг"],
        "Seefahrt (2)": ["гавань", "потяг"],
        "Bahn": ["потяг", "потяг"],
    }
    assert state["settings"] == before["settings"]
    result = restore.last_result(profiles.here)
    assert result is not None and result.is_new and result.can_undo and result.time == NOW
    assert result.added == Added(2, 1, 2, 1, 1, 1, 0)
    restore.mark_seen(profiles.here)
    result = restore.last_result(profiles.here)
    assert result is not None and not result.is_new


def test_the_same_backup_twice_adds_nothing(profiles: Profiles) -> None:
    profiles.restore("merge")
    state = profiles.state()
    profiles.restore("merge")
    assert profiles.state() == state
    result = restore.last_result(profiles.here)
    assert result is not None and result.added == Added(0, 0, 0, 3, 2, 3, 0)


def test_a_merged_history_survives_the_next_translation(profiles: Profiles) -> None:
    profiles.restore("merge", limit=3)
    assert profiles.state()["history"] == ["zwei", "drei", "neun"]
    result = restore.last_result(profiles.here)
    assert result is not None and result.added.dropped == 1
    HistoryStore(profiles.here / HISTORY, 3).add(
        source_lang=Language.DE,
        target_lang=Language.UK,
        source_text="neu",
        target_text="нове",
        provider="DLX",
    )
    assert profiles.state()["history"] == ["drei", "neun", "neu"]


def test_replace_takes_the_place_of_the_parts_in_the_file(profiles: Profiles) -> None:
    profiles.restore("replace", limit=1)
    state = profiles.state()
    # The limit is the one of the restored settings.
    assert state["history"] == ["zwei", "drei", "neun"] and state["saved"] == ["vier", "fünf"]
    assert state["glossaries"] == {
        "Bahn": ["потяг", "потяг"],
        "Reise": ["вокзал", "потяг"],
        "Seefahrt": ["гавань", "потяг"],
    }
    (bahn,) = (
        item.id for item in GlossaryStore(profiles.here / GLOSSARIES).list() if item.name == "Bahn"
    )
    settings = state["settings"]
    assert settings == {"theme": "dark", "window_geometry": "00ff", "chosen_glossaries": [bahn]}


def test_replace_keeps_the_history_if_the_file_has_none(profiles: Profiles) -> None:
    profiles.make(with_history=False)
    profiles.restore("replace")
    assert profiles.state()["history"] == ["eins", "drei"]


def test_a_backup_moves_to_an_empty_profile(profiles: Profiles, tmp_path: Path) -> None:
    profiles.here = tmp_path / "empty"
    profiles.here.mkdir()
    profiles.restore("replace")
    assert profiles.state()["history"] == ["zwei", "drei", "neun"]
    restore.stage_undo(profiles.here, history_limit=5)
    restore.carry_out(profiles.here, now=NOW)
    state = profiles.state()
    assert not state["history"] and not state["saved"] and not state["glossaries"]
    assert state["settings"] == {}


def undo(profiles: Profiles) -> None:
    restore.stage_undo(profiles.here, history_limit=500)
    restore.carry_out(profiles.here, now=NOW)


@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_undo_brings_everything_back_and_keeps_new_history(profiles: Profiles, mode: str) -> None:
    before = profiles.state()
    profiles.restore(mode)
    HistoryStore(profiles.here / HISTORY, 500).add(
        source_lang=Language.DE,
        target_lang=Language.UK,
        source_text="neu",
        target_text="нове",
        provider="DLX",
    )
    assert restore.count_changes(profiles.here) == 0
    undo(profiles)
    assert profiles.state() == before | {"history": ["eins", "drei", "neu"]}
    result = restore.last_result(profiles.here)
    assert result is not None and result.mode == "undo" and not result.can_undo
    assert not list(profiles.here.glob("restore/**/*.sqlite3"))


def test_an_undone_merge_keeps_changed_settings(profiles: Profiles) -> None:
    profiles.restore("merge")
    (profiles.here / SETTINGS).write_text('{"theme": "dark"}')
    assert restore.count_changes(profiles.here) == 0
    undo(profiles)
    assert profiles.state()["settings"] == {"theme": "dark"}


def test_changes_after_a_restore_are_counted(profiles: Profiles) -> None:
    profiles.restore("replace")
    path = profiles.here / SETTINGS
    settings = json.loads(path.read_text())
    # The end of the app saves these without a word.
    settings |= {"source_lang": "PL", "window_geometry": "bb", "cloud_cache_epoch": "1"}
    path.write_text(json.dumps(settings))
    assert restore.count_changes(profiles.here) == 0
    path.write_text(json.dumps(settings | {"theme": "light", "retries": 1}))
    store = GlossaryStore(profiles.here / GLOSSARIES)
    first, second, _third = store.list()
    assert first.id is not None and second.id is not None
    store.merge(first.id, [GlossaryEntry("Kai", "причал")])
    store.delete(second.id)
    store.save(Glossary("Neu", Language.DE, Language.UK), [])
    saved = SavedStore(profiles.here / HISTORY)
    saved.add(entry("sechs", 6))
    saved.delete(saved.search("")[-1].id)
    assert restore.count_changes(profiles.here) == 7


def test_the_copies_go_after_a_week_or_with_the_history(profiles: Profiles) -> None:
    profiles.restore("merge")
    restore.carry_out(profiles.here, now=NOW + timedelta(days=7))
    assert restore.has_copies(profiles.here)
    restore.carry_out(profiles.here, now=NOW + timedelta(days=7, minutes=1))
    assert not restore.has_copies(profiles.here)
    result = restore.last_result(profiles.here)
    assert result is not None and not result.can_undo
    profiles.restore("merge")
    restore.forget_copies(profiles.here)
    assert not restore.has_copies(profiles.here)


def test_a_file_that_changed_since_its_check_is_refused(profiles: Profiles) -> None:
    before = profiles.state()
    profiles.copy.write_bytes(b"other")
    with pytest.raises(DamagedBackupError):
        restore.stage(profiles.here, profiles.copy, "merge", history_limit=5)
    restore.carry_out(profiles.here, now=NOW)
    assert profiles.state() == before and restore.take_failure(profiles.here) is None


def test_a_withdrawn_restore_does_not_happen(profiles: Profiles) -> None:
    before = profiles.state()
    restore.stage(profiles.here, profiles.copy, "replace", history_limit=5)
    restore.withdraw(profiles.here)
    restore.carry_out(profiles.here, now=NOW)
    assert profiles.state() == before


class Killed(BaseException):
    """The process ends here, so no `except Exception` may help."""


class Steps:
    """Stops the work at a chosen step that changes a file."""

    NAMES = "_write", "_patiently", "_copy", "_flush", "_delete", "create_database", "_finish"

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.done = 0
        self.last = 1 << 30
        for name in self.NAMES:
            monkeypatch.setattr(restore, name, self.wrap(getattr(restore, name)))

    def wrap(self, action: Callable[..., Any]) -> Callable[..., Any]:
        def step(*args: Any, **options: Any) -> Any:
            self.count()
            result = action(*args, **options)
            self.count()
            return result

        return step

    def count(self) -> None:
        self.done += 1
        if self.done == self.last:
            raise Killed


@pytest.mark.parametrize("mode", ["merge", "replace", "undo"])
def test_an_end_at_any_step_leaves_all_old_or_all_new_data(
    profiles: Profiles, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "undo":
        profiles.restore("replace")
        restore.stage_undo(profiles.here, history_limit=500)
    else:
        restore.stage(profiles.here, profiles.copy, mode, history_limit=500)  # type: ignore[arg-type]
    old = profiles.state()
    start = profiles.here.parent / "start"
    shutil.copytree(profiles.here, start)
    # Hundreds of starts, and none of them needs the real disk.
    monkeypatch.setattr(restore.os, "fsync", lambda _file: None)
    steps = Steps(monkeypatch)
    restore.carry_out(profiles.here, now=NOW)
    count, new = steps.done, profiles.state()
    assert old != new and count > 20

    ends = set()
    for last in range(1, count + 1):
        # The start after it can end too.
        again = (None, 1, 4)[last % 3]
        shutil.rmtree(profiles.here)
        shutil.copytree(start, profiles.here)
        steps.done, steps.last = 0, last
        with pytest.raises(Killed):
            restore.carry_out(profiles.here, now=NOW)
        if again is not None:
            steps.done, steps.last = 0, again
            with suppress(Killed):
                restore.carry_out(profiles.here, now=NOW)
        steps.last = 1 << 30
        restore.carry_out(profiles.here, now=NOW)
        state = profiles.state()
        assert state in (old, new), (last, again)
        ends.add(state == new)
        failure = restore.take_failure(profiles.here)
        assert (failure == "stopped") is (state == old), (last, again)
        # A finished restore always tells what it did, and always keeps the way back.
        result = restore.last_result(profiles.here)
        assert result is not None or state == old
        if state == new:
            assert result is not None and result.mode == mode
            assert result.can_undo is (mode != "undo"), (last, again)
        elif mode == "undo":
            assert restore.has_copies(profiles.here), (last, again)
        assert not (profiles.here / "restore" / "next").exists()
        # Work after that is never taken back by another start.
        (profiles.here / SETTINGS).write_text('{"theme": "system"}')
        restore.carry_out(profiles.here, now=NOW)
        assert profiles.state()["settings"] == {"theme": "system"}
    assert ends == {True, False}


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (OSError(errno.ENOSPC, "full"), "space"),
        (OSError(errno.EIO, "broken"), "other"),
        (ValueError("text of the user"), "other"),
    ],
)
def test_a_failure_changes_nothing_and_says_why(
    profiles: Profiles,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    reason: str,
) -> None:
    before = profiles.state()
    monkeypatch.setattr(restore, "create_database", lambda *_args: (_ for _ in ()).throw(error))
    profiles.restore("merge")
    assert profiles.state() == before
    assert restore.take_failure(profiles.here) == reason
    assert restore.take_failure(profiles.here) is None
    assert "text of the user" not in caplog.text


def test_a_full_disk_of_sqlite_is_named(
    profiles: Profiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fill_disk(path: Path, *_args: Any) -> None:
        with sqlite3.connect(path) as connection:
            connection.execute("PRAGMA max_page_count = 1")
            connection.execute("CREATE TABLE a (b)")

    monkeypatch.setattr(restore, "create_database", fill_disk)
    profiles.restore("merge")
    assert restore.take_failure(profiles.here) == "space"


def test_a_failed_restore_keeps_the_undo_of_the_last_one(
    profiles: Profiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = profiles.state()
    profiles.restore("merge")
    with monkeypatch.context() as patch:
        patch.setattr(restore, "create_database", lambda *_args: 1 / 0)
        profiles.restore("replace")
    assert restore.take_failure(profiles.here) == "other"
    undo(profiles)
    assert profiles.state() == before


def test_mixed_data_is_never_opened(profiles: Profiles, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither the exchange nor the way back works, so the next start has to try again."""
    before = profiles.state()
    restore.stage(profiles.here, profiles.copy, "replace", history_limit=5)
    monkeypatch.setattr(restore, "_PATIENCE", 0.0)
    replace, moved = Path.replace, []

    def held(self: Path, target: Path) -> Path:
        if target.parent == profiles.here:
            moved.append(target.name)
            if len(moved) > 1:
                raise PermissionError("held by another program")
        return replace(self, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", held)
        with pytest.raises(MixedDataError):
            restore.carry_out(profiles.here, now=NOW)
    restore.carry_out(profiles.here, now=NOW)
    assert profiles.state() == before and restore.take_failure(profiles.here) == "stopped"


def test_the_journal_of_a_crash_is_applied_first(profiles: Profiles) -> None:
    before = profiles.state()
    path = profiles.here / HISTORY
    connection = sqlite3.connect(path, isolation_level=None)
    connection.execute("PRAGMA cache_size = 1")
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("UPDATE history SET source_text = printf('%.90000c', 'x')")
    crashed = profiles.here.parent / "crashed"
    crashed.mkdir()
    for name in (HISTORY, f"{HISTORY}-journal"):
        shutil.copyfile(profiles.here / name, crashed / name)
    connection.execute("ROLLBACK")
    connection.close()
    for name in (HISTORY, f"{HISTORY}-journal"):
        shutil.copyfile(crashed / name, profiles.here / name)
    profiles.restore("merge")
    assert profiles.state()["history"] == ["eins", "zwei", "drei", "neun"]
    undo(profiles)
    assert profiles.state() == before


def test_copies_that_cannot_move_are_not_lost(
    profiles: Profiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A virus scanner can hold a file in the folder that has to get another name."""
    before = profiles.state()
    monkeypatch.setattr(restore, "_PATIENCE", 0.0)
    rename = Path.rename

    def held(self: Path, target: Path) -> Path:
        if self.name == "next":
            raise PermissionError("held by another program")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", held)
    profiles.restore("replace")
    new = profiles.state()
    result = restore.last_result(profiles.here)
    assert result is not None and result.can_undo and result.is_new
    restore.mark_seen(profiles.here)
    restore.carry_out(profiles.here, now=NOW)
    result = restore.last_result(profiles.here)
    assert result is not None and result.can_undo and not result.is_new
    assert profiles.state() == new
    with pytest.raises(PermissionError):
        # It would have to delete them.
        restore.stage_undo(profiles.here, history_limit=5)
    assert restore.has_copies(profiles.here)
    monkeypatch.setattr(Path, "rename", rename)
    undo(profiles)
    assert profiles.state() == before


def test_a_held_marker_is_not_a_missing_one(
    profiles: Profiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = profiles.state()
    monkeypatch.setattr(restore, "_PATIENCE", 0.0)
    restore.stage(profiles.here, profiles.copy, "replace", history_limit=5)
    replace, moved = Path.replace, []

    def killed(self: Path, target: Path) -> Path:
        if target.parent == profiles.here:
            moved.append(target.name)
            if len(moved) > 1:
                raise Killed
        return replace(self, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", killed)
        with pytest.raises(Killed):
            restore.carry_out(profiles.here, now=NOW)
    marker = profiles.here / "restore" / "next" / "marker.json"
    assert json.loads(marker.read_text())["state"] == "exchanging"
    read = Path.read_text

    def held(self: Path, *args: Any, **options: Any) -> str:
        if self == marker:
            raise PermissionError("held by another program")
        return read(self, *args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", held)
        with pytest.raises(MixedDataError):
            restore.carry_out(profiles.here, now=NOW)
    restore.carry_out(profiles.here, now=NOW)
    assert profiles.state() == before


def test_a_kept_history_keeps_its_limit(profiles: Profiles) -> None:
    (profiles.other / SETTINGS).write_text('{"theme": "dark", "history_limit": 1}')
    profiles.make(with_history=False)
    profiles.restore("replace")
    assert profiles.state()["settings"] == {
        "theme": "dark",
        "window_geometry": "00ff",
        "history_limit": 4,
    }


def test_only_history_that_stays_counts_as_added(profiles: Profiles) -> None:
    profiles.restore("merge", limit=1)
    result = restore.last_result(profiles.here)
    # Of "zwei", "drei" and "neun" only the last one is there now, and "drei" was there before.
    assert result is not None
    added = result.added
    assert (added.history, added.known_history, added.dropped) == (1, 1, 3)


def test_a_cancelled_preparation_leaves_no_marker(profiles: Profiles) -> None:
    def stop(share: float) -> None:
        if share == 1.0:
            raise BackupCancelledError

    with pytest.raises(BackupCancelledError):
        restore.stage(profiles.here, profiles.copy, "merge", history_limit=5, progress=stop)
    before = profiles.state()
    restore.carry_out(profiles.here, now=NOW)
    assert profiles.state() == before


def test_a_full_disk_does_not_stop_a_start(
    profiles: Profiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles.restore("merge")

    def full(*_args: Any) -> None:
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(restore, "_write", full)
    restore.mark_seen(profiles.here)
    result = restore.last_result(profiles.here)
    assert result is not None and result.is_new


def test_a_database_with_wrong_text_is_a_usual_failure(profiles: Profiles) -> None:
    with sqlite3.connect(profiles.here / HISTORY) as connection:
        connection.execute("UPDATE history SET source_text = CAST(x'ff41' AS TEXT)")
    profiles.restore("merge")
    assert restore.take_failure(profiles.here) == "other"


@pytest.mark.parametrize("name", [HISTORY, GLOSSARIES, SETTINGS])
def test_incomplete_copies_are_no_way_back(profiles: Profiles, name: str) -> None:
    profiles.restore("replace")
    state = profiles.state()
    restore.stage_undo(profiles.here, history_limit=5)
    # Lost after the click, or after an expiry that another program has disturbed.
    (profiles.here / "restore" / "last" / "old" / name).unlink()
    result = restore.last_result(profiles.here)
    assert result is not None and not result.can_undo
    restore.carry_out(profiles.here, now=NOW)
    assert profiles.state() == state and restore.take_failure(profiles.here) == "other"


@pytest.mark.parametrize("way", ["week", "history", "undo"])
def test_held_copies_never_come_back(
    profiles: Profiles, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    profiles.restore("replace")
    folder = profiles.here / "restore"
    # The files cannot be deleted, but their folder can get another name.
    monkeypatch.setattr(restore, "_delete", lambda _folder: None)
    if way == "week":
        restore.carry_out(profiles.here, now=NOW + timedelta(days=8))
    elif way == "history":
        restore.forget_copies(profiles.here)
    else:
        monkeypatch.undo()
        delete = restore._delete
        monkeypatch.setattr(
            restore, "_delete", lambda path: None if "dropped" in path.name else delete(path)
        )
        undo(profiles)
    result = restore.last_result(profiles.here)
    assert result is not None and not result.can_undo and not restore.has_copies(profiles.here)
    monkeypatch.undo()
    # The next restore takes the rest along.
    profiles.restore("merge")
    assert not list(folder.rglob("dropped*"))


def test_a_withdrawal_spares_a_finished_restore(
    profiles: Profiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(restore, "_finish", lambda _area: None)
    profiles.restore("merge")
    monkeypatch.undo()
    assert (profiles.here / "restore" / "next" / "old").is_dir()
    restore.withdraw(profiles.here)
    assert restore.has_copies(profiles.here)
    restore.carry_out(profiles.here, now=NOW)
    result = restore.last_result(profiles.here)
    assert result is not None and result.can_undo


@pytest.mark.parametrize("content", ["{", "[]", None])
def test_a_damaged_result_does_not_stop_a_start(
    profiles: Profiles, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:
    monkeypatch.setattr(restore, "_finish", lambda _area: None)
    profiles.restore("merge")
    monkeypatch.undo()
    state = profiles.state()
    path = profiles.here / "restore" / "next" / "result.json"
    path.unlink()
    if content is not None:
        path.write_text(content)
    restore.carry_out(profiles.here, now=NOW)
    assert profiles.state() == state and restore.last_result(profiles.here) is None
    profiles.restore("merge")
    assert restore.last_result(profiles.here) is not None


def test_a_cleared_history_goes_even_if_its_copy_is_held(profiles: Profiles) -> None:
    profiles.restore("replace")
    folder = profiles.here / "restore" / "last"
    # Windows moves no folder with an open file.
    with (folder / "old" / HISTORY).open("rb"):
        start = monotonic()
        assert not restore.forget_copies(profiles.here)
        assert monotonic() - start < 1
        assert (folder / "old").is_dir()
        result = restore.last_result(profiles.here)
        assert result is not None and not result.can_undo
        assert not restore.has_copies(profiles.here)
    restore.carry_out(profiles.here, now=NOW)
    assert not (folder / "old").exists()
    profiles.restore("merge")
    assert restore.has_copies(profiles.here)
    shutil.rmtree(profiles.here / "restore")
    assert restore.forget_copies(profiles.here)
