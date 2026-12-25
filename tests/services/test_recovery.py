import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from threading import Timer

import pytest

from dlx_tray.fileio.translation import SourceOverwriteError
from dlx_tray.services.recovery import (
    RecoveryStore,
    new_key,
    save_beside_others,
    save_copy,
)


def _write(store: RecoveryStore, folder: Path, name: str = "one-translated.txt") -> str:
    key = new_key()
    store.write(key, name, folder / "one.txt", lambda path: path.write_text("Eins"))
    return key


def test_a_kept_file_survives_with_its_name_and_time(tmp_path: Path) -> None:
    folder = tmp_path / "profile" / "unsaved"
    key = _write(RecoveryStore(folder), tmp_path)
    [file] = RecoveryStore(folder).list()
    assert (file.key, file.name, file.source) == (key, "one-translated.txt", tmp_path / "one.txt")
    assert file.content.read_text() == "Eins"
    assert abs((datetime.now(UTC) - file.created).total_seconds()) < 60
    RecoveryStore(folder).remove(key)
    assert RecoveryStore(folder).list() == () and not list(folder.iterdir())


def test_a_failed_or_interrupted_copy_is_never_offered(tmp_path: Path) -> None:
    store = RecoveryStore(tmp_path / "unsaved")

    def fail(path: Path) -> None:
        path.write_text("half")
        raise OSError

    with pytest.raises(OSError):
        store.write(new_key(), "one.txt", tmp_path / "one.txt", fail)
    assert not list((tmp_path / "unsaved").iterdir())
    # The app was killed while it wrote.
    left = tmp_path / "unsaved" / f"{new_key()}.tmp"
    left.mkdir()
    assert store.list() == ()
    store.clean()
    assert not left.exists()


def test_without_the_folder_there_is_nothing(tmp_path: Path) -> None:
    store = RecoveryStore(tmp_path / "unsaved")
    assert store.list() == ()
    store.remove(new_key())
    store.remove("../unsaved")
    assert not (tmp_path / "unsaved").exists()


@pytest.mark.parametrize(
    "about",
    [
        "{",
        "[]",
        '{"name": "one.txt", "source": "one.txt", "created": "now"}',
        '{"name": "one.txt", "source": "one.txt", "created": "2026-12-25T10:00:00"}',
        '{"name": "one.exe", "source": "one.txt", "created": "2026-12-25T10:00:00+00:00"}',
        '{"name": "one.docx", "source": "one.txt", "created": "2026-12-25T10:00:00+00:00"}',
    ],
)
def test_a_damaged_entry_does_not_hide_the_others(
    tmp_path: Path, about: str, caplog: pytest.LogCaptureFixture
) -> None:
    store = RecoveryStore(tmp_path / "unsaved")
    good, bad = _write(store, tmp_path), _write(store, tmp_path)
    (tmp_path / "unsaved" / bad / "about.json").write_text(about, encoding="utf-8")
    assert [file.key for file in store.list()] == [good]
    # It stays for somebody who looks for it, and the log has no name.
    assert (tmp_path / "unsaved" / bad / "file.txt").exists() and "one" not in caplog.text


def test_a_name_cannot_lead_out_of_the_folder(tmp_path: Path) -> None:
    store = RecoveryStore(tmp_path / "unsaved")
    key = _write(store, tmp_path)
    about = tmp_path / "unsaved" / key / "about.json"
    values = json.loads(about.read_text(encoding="utf-8")) | {"name": "../../evil.txt"}
    about.write_text(json.dumps(values), encoding="utf-8")
    [file] = store.list()
    assert file.name == "evil.txt"
    assert save_beside_others(file, tmp_path) == tmp_path / "evil.txt"


def test_the_newest_file_stands_first(tmp_path: Path) -> None:
    store = RecoveryStore(tmp_path / "unsaved")
    keys = [_write(store, tmp_path) for _ in range(3)]
    for number, key in enumerate(keys):
        about = tmp_path / "unsaved" / key / "about.json"
        values = json.loads(about.read_text(encoding="utf-8"))
        values["created"] = f"2026-12-2{number}T10:00:00+00:00"
        about.write_text(json.dumps(values), encoding="utf-8")
    assert [file.key for file in store.list()] == keys[::-1]


def test_saving_never_replaces_the_original(tmp_path: Path) -> None:
    store = RecoveryStore(tmp_path / "unsaved")
    (tmp_path / "one.txt").write_text("One")
    _write(store, tmp_path)
    [file] = store.list()
    for path in (tmp_path / "one.txt", tmp_path / "unsaved" / ".." / "one.txt"):
        with pytest.raises(SourceOverwriteError):
            save_copy(file, path)
    assert (tmp_path / "one.txt").read_text() == "One"
    target = tmp_path / "target.txt"
    target.write_text("old")
    save_copy(file, target)
    assert target.read_text() == "Eins"
    assert not list(tmp_path.glob("tmp*"))


def test_saving_into_a_folder_keeps_what_is_there(tmp_path: Path) -> None:
    store, folder = RecoveryStore(tmp_path / "unsaved"), tmp_path / "all"
    folder.mkdir()
    _write(store, tmp_path)
    [file] = store.list()
    names = [save_beside_others(file, folder).name for _ in range(3)]
    assert names == ["one-translated.txt", "one-translated (2).txt", "one-translated (3).txt"]
    with pytest.raises(OSError):
        save_beside_others(file, tmp_path / "missing")
    assert len(list(folder.iterdir())) == 3


def test_a_scanner_that_holds_the_new_file_does_not_destroy_it(tmp_path: Path) -> None:
    store, streams = RecoveryStore(tmp_path / "unsaved"), []

    def export(path: Path) -> None:
        path.write_text("Eins")
        streams.append(path.open("rb"))
        Timer(0.3, streams[0].close).start()

    store.write(new_key(), "one.txt", tmp_path / "one.txt", export)
    assert [file.content.read_text() for file in store.list()] == ["Eins"]


def test_a_long_name_gets_a_number_too(tmp_path: Path) -> None:
    store, folder = RecoveryStore(tmp_path / "unsaved"), tmp_path / "all"
    folder.mkdir()
    file = store.write(
        new_key(), f"{'n' * 251}.txt", tmp_path / "one.txt", lambda path: path.write_text("Eins")
    )
    # Long paths are not allowed everywhere, so the folder is reached without this limit.
    long = Path("\\\\?\\" + str(folder.resolve())) if sys.platform == "win32" else folder
    names = [save_beside_others(file, long).name for _ in range(2)]
    assert names == [f"{'n' * 251}.txt", f"{'n' * 247} (2).txt"]
