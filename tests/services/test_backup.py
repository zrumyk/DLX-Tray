"""Write a backup, read it back and refuse everything that is not one."""

import json
import random
import zipfile
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from dlx_tray.config import portable_preferences
from dlx_tray.core.models import GlossaryEntry, Language
from dlx_tray.services import backup
from dlx_tray.services.backup import (
    GLOSSARIES,
    HISTORY,
    BackupCancelledError,
    Counts,
    DamagedBackupError,
    LargeBackupError,
    NewerBackupError,
)
from dlx_tray.services.glossary import Glossary, GlossaryStore
from dlx_tray.services.history import HistoryEntry, create_database

START = datetime(2026, 12, 1, 8, tzinfo=UTC)


def entry(text: str, minute: int, **values: Any) -> HistoryEntry:
    fields = {
        "id": 0,
        "created_at": START + timedelta(minutes=minute),
        "source_lang": Language.DE,
        "target_lang": Language.UK,
        "source_text": text,
        "target_text": f"[{text}]",
        "provider": "DLX",
    }
    return HistoryEntry(**fields | values)


def fill(
    folder: Path,
    *,
    history: tuple[HistoryEntry, ...] = (),
    saved: tuple[HistoryEntry, ...] = (),
    glossaries: dict[str, str] | None = None,
    settings: dict[str, object] | None = None,
) -> dict[str, int]:
    """Make a profile and return the numbers of its glossaries, which map a German word."""
    folder.mkdir(exist_ok=True)
    create_database(folder / HISTORY, history, saved)
    store = GlossaryStore(folder / GLOSSARIES)
    numbers = {}
    for name, target in (glossaries or {}).items():
        added = store.save(
            Glossary(name, Language.DE, Language.UK, "Notes"),
            [GlossaryEntry("Hafen", target, 3, "NOUN", "=1+1"), GlossaryEntry("Zug", "потяг")],
        )
        assert added.id is not None
        numbers[name] = added.id
    if settings is not None:
        (folder / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    return numbers


@pytest.fixture
def profile(tmp_path: Path) -> Path:
    folder = tmp_path / "profile"
    fill(
        folder,
        history=(entry("eins", 1), entry("zwei\n\0drei\u2028", 2, file_name="Brief.docx")),
        saved=(entry("vier", 3),),
        glossaries={"Seefahrt": "порт"},
        settings={"settings_version": 3, "theme": "dark", "window_geometry": "00ff"},
    )
    return folder


def make(profile: Path, *, with_history: bool = True) -> Path:
    path = profile.parent / "copy.dlxbackup"
    backup.create(profile, path, version="4.7.0", with_history=with_history)
    return path


def test_a_backup_brings_everything_back(profile: Path) -> None:
    assert backup.count_data(profile) == Counts(1, 1, 2)
    copy = backup.read(make(profile))
    assert copy.counts == Counts(1, 1, 2) and copy.version == "4.7.0"
    assert abs(datetime.now(UTC) - copy.created) < timedelta(minutes=1)
    assert [item.source_text for item in copy.history or ()] == ["eins", "zwei\n\0drei\u2028"]
    assert copy.history is not None and copy.history[1].file_name == "Brief.docx"
    assert copy.saved[0].created_at == START + timedelta(minutes=3)
    (glossary,) = copy.glossaries
    assert glossary.glossary.name == "Seefahrt" and glossary.glossary.description == "Notes"
    assert GlossaryEntry("Hafen", "порт", 3, "NOUN", "=1+1") in glossary.entries
    # The place of the window belongs to this computer.
    assert copy.settings == {"settings_version": 3, "theme": "dark"}


def test_the_history_is_left_out_unless_it_is_wanted(profile: Path) -> None:
    path = make(profile, with_history=False)
    assert backup.read(path).history is None and backup.read(path).counts.history is None
    with zipfile.ZipFile(path) as archive:
        assert "history.jsonl" not in archive.namelist()
        assert b"eins" not in b"".join(archive.read(name) for name in archive.namelist())


def test_an_empty_profile_can_be_copied(tmp_path: Path) -> None:
    folder = tmp_path / "empty"
    folder.mkdir()
    assert backup.count_data(folder) == Counts(0, 0, 0)
    assert backup.read(make(folder)).counts == Counts(0, 0, 0)
    assert not list(folder.iterdir())


def test_keys_and_tokens_are_never_in_the_file(
    profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = "deepl-secret", "free-secret", "paid-secret", "dlx-secret"
    names = "deepl_api_key", "gemini_free_key", "gemini_paid_key", "deeplx_token"
    for name, secret in zip(names, secrets, strict=True):
        monkeypatch.setenv(f"DLX_{name.upper()}", secret)
    monkeypatch.setenv("DLX_THEME", "light")
    settings = {"provider_mode": "automatic", "theme": "dark"} | dict(
        zip(names, secrets, strict=True)
    )
    (profile / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    path = make(profile)
    with zipfile.ZipFile(path) as archive:
        content = b"".join(archive.read(name) for name in archive.namelist())
    assert not any(secret.encode() in content for secret in secrets)
    # Also not what the environment only replaces for now.
    assert backup.read(path).settings["theme"] == "dark"


def test_nothing_is_left_after_a_failure(profile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = profile.parent / "copy.dlxbackup"
    path.write_bytes(b"older copy")

    def stop(share: float) -> None:
        if share > 0.5:
            raise BackupCancelledError

    with pytest.raises(BackupCancelledError):
        backup.create(profile, path, version="1", with_history=True, progress=stop)
    # What was written is read again before it gets the name.
    monkeypatch.setattr(backup, "_line", lambda _entry: b"{}\n")
    with pytest.raises(DamagedBackupError):
        backup.create(profile, path, version="1", with_history=True)
    assert path.read_bytes() == b"older copy"
    assert {item.name for item in profile.parent.iterdir()} == {"copy.dlxbackup", "profile"}


def test_the_progress_only_grows(profile: Path) -> None:
    shares: list[float] = []
    path = profile.parent / "copy.dlxbackup"
    backup.create(profile, path, version="1", with_history=True, progress=shares.append)
    assert shares == sorted(shares) and shares[0] >= 0 and shares[-1] <= 1


type Change = Callable[[dict[str, bytes]], object]


def change(path: Path, edit: Change, *, repair: bool = False) -> None:
    """Write the archive again with other contents, and with fitting digests if wanted."""
    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    edit(parts)
    if repair:
        import hashlib

        manifest = json.loads(parts["manifest.json"])
        for name, about in manifest["parts"].items():
            about |= {"size": len(parts[name]), "sha256": hashlib.sha256(parts[name]).hexdigest()}
        parts["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in parts.items():
            archive.writestr(name, content)


def edit_json(name: str, edit: Callable[[Any], object]) -> Change:
    def apply(parts: dict[str, bytes]) -> None:
        data = json.loads(parts[name])
        edit(data)
        parts[name] = json.dumps(data).encode()

    return apply


def replaced(name: str, old: bytes, new: bytes) -> Change:
    def apply(parts: dict[str, bytes]) -> None:
        assert old in parts[name]
        parts[name] = parts[name].replace(old, new)

    return apply


@pytest.mark.parametrize(
    "edit",
    [
        lambda parts: parts.pop("manifest.json"),
        lambda parts: parts.pop("saved.jsonl"),
        lambda parts: parts.update({"manifest.json": b"[" * 100_000}),
        lambda parts: parts.update({"manifest.json": b" " * (1 << 21)}),
        replaced("history.jsonl", b"eins", b"zehn"),
        edit_json("manifest.json", lambda data: data.update(format="1")),
        edit_json("manifest.json", lambda data: data["parts"].update({"../x": {}})),
        edit_json("manifest.json", lambda data: data["parts"]["saved.jsonl"].update(size=1 << 40)),
        edit_json("manifest.json", lambda data: data["parts"]["saved.jsonl"].update(size=-1)),
        edit_json("manifest.json", lambda data: data["parts"]["saved.jsonl"].update(count=7)),
        edit_json("manifest.json", lambda data: data["parts"].pop("glossaries.json")),
        edit_json("manifest.json", lambda data: data.update(created="yesterday")),
        edit_json("manifest.json", lambda data: data.update(created="2026-12-01T08:00:00")),
        edit_json("manifest.json", lambda data: data.update(app_version=4)),
        edit_json("manifest.json", lambda data: data.update(created="1960-01-01T00:00:00+00:00")),
        edit_json("manifest.json", lambda data: data.update(created="0001-01-01T00:00:00+14:00")),
        edit_json(
            "manifest.json", lambda data: data["parts"]["settings.json"].update(size=1 << 21)
        ),
    ],
)
def test_a_damaged_file_is_refused(profile: Path, edit: Change) -> None:
    path = make(profile)
    change(path, edit)
    with pytest.raises(DamagedBackupError) as caught:
        backup.read(path)
    assert not isinstance(caught.value, NewerBackupError)


@pytest.mark.parametrize(
    "edit",
    [
        replaced("saved.jsonl", b'"vier"', b"7"),
        replaced("saved.jsonl", b'"UK"', b'"XX"'),
        replaced("saved.jsonl", b"vier", b"\\ud800"),
        replaced("saved.jsonl", b"+00:00", b""),
        lambda parts: parts.update({"saved.jsonl": parts["saved.jsonl"] * 2}),
        edit_json("glossaries.json", lambda data: data[0].update(name=" ")),
        edit_json("glossaries.json", lambda data: data[0].update(target_lang="auto")),
        edit_json("glossaries.json", lambda data: data[0]["entries"][0].update(priority="3")),
        edit_json("glossaries.json", lambda data: data[0]["entries"][0].update(target_term="")),
        lambda parts: parts.update({"settings.json": b"[]"}),
    ],
)
def test_wrong_contents_are_refused_even_with_right_digests(profile: Path, edit: Change) -> None:
    path = make(profile)
    change(path, edit, repair=True)
    with pytest.raises(DamagedBackupError):
        backup.read(path)


def test_random_damage_is_always_a_damaged_file(profile: Path) -> None:
    path = make(profile)
    whole = path.read_bytes()
    chance = random.Random(4)
    for _ in range(400):
        content = bytearray(whole)
        for _ in range(3):
            content[chance.randrange(len(content))] = chance.randrange(256)
        path.write_bytes(content)
        # Some places have no meaning.
        with suppress(DamagedBackupError):
            backup.read(path)


@pytest.mark.parametrize("content", [b"", b"PK\3\4", b"DLX", b"\0" * 5000])
def test_another_file_is_refused(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "any.dlxbackup"
    path.write_bytes(content)
    with pytest.raises(DamagedBackupError):
        backup.read(path)


def test_a_cut_file_is_refused(profile: Path) -> None:
    path = make(profile)
    whole = path.read_bytes()
    for size in range(0, len(whole), 97):
        path.write_bytes(whole[:size])
        with pytest.raises(DamagedBackupError):
            backup.read(path)


@pytest.mark.parametrize(
    "edit",
    [
        edit_json("manifest.json", lambda data: data.update(format=2)),
        edit_json("settings.json", lambda data: data.update(settings_version=9)),
    ],
)
def test_a_newer_file_says_so(profile: Path, edit: Change) -> None:
    path = make(profile)
    change(path, edit)
    if b'"format": 1' in zipfile.ZipFile(path).read("manifest.json"):
        change(path, lambda _parts: None, repair=True)
    with pytest.raises(NewerBackupError):
        backup.read(path)


def test_unknown_and_wrong_settings_are_left_out() -> None:
    data = {"theme": "purple", "retries": 5, "future": 1, "chosen_glossaries": [2, "x"]}
    assert portable_preferences(data) == {"retries": 5, "chosen_glossaries": [2, "x"]}
    # Settings from before version 3 are understood as at a start.
    old = portable_preferences({"settings_version": 2, "provider_mode": "dlx_only"})
    assert old == {"settings_version": 3, "dlx_mode": "dlx_only"}


def test_too_much_data_is_named_and_leaves_no_file(
    profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(backup._LARGEST_PARTS, "glossaries.json", 100)
    with pytest.raises(LargeBackupError):
        make(profile)
    monkeypatch.undo()
    monkeypatch.setattr(backup, "_LARGEST", 300)
    with pytest.raises(LargeBackupError):
        make(profile)
    assert [item.name for item in profile.parent.iterdir()] == ["profile"]
    monkeypatch.undo()
    path = make(profile)
    monkeypatch.setattr(backup, "_LARGEST_LINE", 100)
    with pytest.raises(DamagedBackupError):
        backup.read(path)
