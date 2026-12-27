"""The words for the cost of AI, before and after a translation, and in the window."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import respx
from PySide6.QtCore import QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from tests.fakes.fake_gemini import gemini_client, gemini_route, translate_all
from tests.fakes.pdf_files import FORM, make_pdf
from tests.ui.qml_view import click, item, open_page, translate, use_ai

from dlx_tray.config import UiLanguage
from dlx_tray.core.models import PriceRange, RequestReport
from dlx_tray.core.pipeline import TranslationJob
from dlx_tray.core.retry import RetryPolicy
from dlx_tray.providers.gemini import GeminiTranslator
from dlx_tray.providers.gemini_usage import GeminiLimits
from dlx_tray.services.cache import TranslationCache
from dlx_tray.ui import ai_prices
from dlx_tray.ui.ai_cost import JobCost, cents, expectation
from dlx_tray.ui.ai_prices import Content
from dlx_tray.ui.localization import interface_language
from dlx_tray.ui.shell import Shell

LANGUAGES: tuple[UiLanguage, UiLanguage] = ("en", "uk")


@pytest.mark.parametrize(
    ("usd", "english", "ukrainian"),
    [
        (0.0001, "less than 0.1 cents", "менше ніж 0,1 цента"),
        (0.006, "0.6 cents", "0,6 цента"),
        (0.01, "1 cent", "1 цент"),
        (0.02, "2 cents", "2 центи"),
        (0.112, "11 cents", "11 центів"),
        (0.211, "21 cents", "21 цент"),
        (0.18, "18 cents", "18 центів"),
        (0.996, "$1.00", "$1,00"),
        (1.234, "$1.23", "$1,23"),
    ],
)
def test_money_is_named_in_words(
    qapp: QApplication, usd: float, english: str, ukrainian: str
) -> None:
    for language, expected in zip(LANGUAGES, (english, ukrainian), strict=True):
        with interface_language(qapp, language):
            assert cents(usd) == expected


@pytest.mark.parametrize(
    ("price", "english", "ukrainian"),
    [
        ((0.0029, 0.0094), "about 1 cent", "близько 1 цента"),
        ((0.0082, 0.0442), "about 1 cent, rarely 5", "близько 1 цента, рідко 5"),
        ((0.0239, 0.0737), "about 3 cents, rarely 8", "близько 3 центів, рідко 8"),
        ((0.55, 1.2), "about 55 cents, rarely $1.20", "близько 55 центів, рідко $1,20"),
        ((1.5, 3.0), "about $1.50, rarely $3.00", "близько $1,50, рідко $3,00"),
    ],
)
def test_a_price_has_a_usual_and_a_rare_side(
    qapp: QApplication, price: tuple[float, float], english: str, ukrainian: str
) -> None:
    for language, expected in zip(LANGUAGES, (english, ukrainian), strict=True):
        with interface_language(qapp, language):
            assert expectation(PriceRange(*price)).replace("\u00a0", " ") == expected


@pytest.mark.parametrize(
    ("usd", "english", "ukrainian"),
    [
        (0.006, "up to 0.6 cents", "до 0,6 цента"),
        (0.01, "up to 1 cent", "до 1 цента"),
        (0.02, "up to 2 cents", "до 2 центів"),
        (0.21, "up to 21 cents", "до 21 цента"),
        (0.22, "up to 22 cents", "до 22 центів"),
        (1.2, "up to $1.20", "до $1,20"),
    ],
)
def test_the_most_that_something_costs_has_its_own_forms(
    qapp: QApplication, usd: float, english: str, ukrainian: str
) -> None:
    for language, expected in zip(LANGUAGES, (english, ukrainian), strict=True):
        with interface_language(qapp, language):
            assert cents(usd, limit=True) == expected


def test_twenty_one_is_singular_in_ukrainian(qapp: QApplication) -> None:
    with interface_language(qapp, "uk"):
        assert expectation(PriceRange(0.21, 0.5)) == "близько\u00a021 цента, рідко\u00a050"
        assert expectation(PriceRange(0.21, 0.21)) == "близько\u00a021 цента"
        assert expectation(PriceRange(0.11, 0.11)) == "близько\u00a011 центів"


def _cost(*reports: RequestReport) -> JobCost:
    cost = JobCost()
    for report in reports:
        cost.add(report)
    return cost


def test_a_job_adds_up_its_requests() -> None:
    free, paid = RequestReport(1, "free", "answered"), RequestReport(2, "paid", "answered", 0.006)
    lost = RequestReport(3, "paid", "lost", 0.04, exact=False)
    assert _cost().text == "free, from the cache" and not _cost().is_paid
    assert _cost(free).text == "free" and _cost(free).amount == ""
    assert _cost(paid).text == "paid, 0.6 cents"
    assert _cost(free, paid).text == "partly paid, 0.6 cents"
    # A silent or refused free key was no help, so the paid one has done it alone.
    for state in ("lost", "refused"):
        assert _cost(RequestReport(1, "free", state), paid).text == "paid, 0.6 cents"
    assert _cost(RequestReport(1, "free", "lost")).text == "free"
    assert _cost(RequestReport(1, "paid", "refused")).text == ""
    # A number of a deleted record can come back in another job.
    refused = _cost(RequestReport(2, "paid", "refused"))
    assert JobCost.total([_cost(paid), refused, _cost(paid)]).amount == "1.2 cents"
    assert _cost(paid, lost).text == "paid, up to 4.6 cents"
    sent = RequestReport(4, "free", "sent", exact=False)
    assert _cost(sent).working == "free" and _cost(paid).working is None
    assert _cost(sent, RequestReport(5, "paid", "sent", 0.04, exact=False)).working == "paid"


type Connect = Callable[..., None]


@pytest.fixture
def connect(shell: Shell, tmp_path: Path) -> Connect:
    def connect(**keys: str) -> None:
        client = gemini_client(tmp_path, **keys)
        job = TranslationJob(
            translator=client, request_delay=0, retry_policy=RetryPolicy(max_attempts=1)
        )
        shell.set_dlx_connection("AI is ready", job, select_job=lambda _options, _ai: job)
        shell.set_ai_prices(client, GeminiLimits())

    return connect


def _plain(text: str) -> str:
    return text.replace("\u00a0", " ")


def _price(shell: Shell) -> str:
    return _plain(shell.prices.price)


def _text(shell: Shell, name: str) -> str:
    return item(shell, name).property("text")


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ({"free": "a"}, "Free"),
        ({"paid": "b"}, "Paid: about 1 cent"),
        ({"free": "a", "paid": "b"}, "Free. With the paid key: about 1 cent"),
    ],
)
def test_the_price_stands_beside_translate(
    shell: Shell, connect: Connect, keys: dict[str, str], expected: str
) -> None:
    use_ai(shell)
    connect(**keys)
    assert _text(shell, "ai_price") == ""
    shell.translation.source_document.setPlainText("The harbour wakes.\n\nMarta writes.")
    assert _price(shell) == expected
    # Notes make a neutral text dearer, and the price says so at once.
    click(shell, "ai_notes")
    assert _price(shell) == expected + (", rarely 5" if "paid" in keys else "")
    click(shell, "ai_more")
    QTest.qWait(30)
    shell.tools.set_deep(True)
    assert ("about 3 cents, rarely 8, instead of" in _plain(shell.prices.deep_note)) == (
        "paid" in keys
    )
    assert ("it adds about" in _plain(shell.prices.check_note)) == ("paid" in keys)
    assert len(shell.prices.today) == len(keys)
    use_ai(shell, False)
    assert not item(shell, "ai_price").isVisible() and not shell.prices.status


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ({"free": "a"}, "Free"),
        ({"paid": "b"}, "The price is known after the text is read."),
        ({"free": "a", "paid": "b"}, "The price is known after the text is read."),
    ],
)
def test_a_scan_says_what_is_known_about_its_price(
    shell: Shell,
    qtbot: QtBot,
    connect: Connect,
    tmp_path: Path,
    keys: dict[str, str],
    expected: str,
) -> None:
    urls = []
    for name in ("scan", "other"):
        path = tmp_path / f"{name}.pdf"
        path.write_bytes(make_pdf(FORM))
        urls.append(QUrl.fromLocalFile(str(path)))
    text = tmp_path / "text.txt"
    text.write_text("The harbour wakes.", encoding="utf-8")
    open_page(shell, "files")
    use_ai(shell)
    connect(**keys)
    shell.open_files(urls[:1])
    qtbot.waitUntil(lambda: shell.files.only_pictures and not shell.is_busy)
    # Without the tick nothing is sent.
    assert _price(shell) == ""
    shell.files.translate_pictures(True)
    label = item(shell, "ai_price_pictures")
    assert _price(shell) == expected and label.isVisible()
    for width in (1_100, 640):
        shell.window.setWidth(width)
        QTest.qWait(50)
        assert not label.property("truncated")
    use_ai(shell, False)
    assert _price(shell) == "" and not label.isVisible()
    use_ai(shell)
    shell.close_file()

    shell.open_files(urls)
    queue = shell.files.queue
    qtbot.waitUntil(lambda: queue.waiting == 2 and not shell.is_busy)
    assert _text(shell, "ai_price") == expected and not item(shell, "ai_price").property(
        "truncated"
    )
    # A text beside them has a price, and the images are named as before.
    shell.open_files([QUrl.fromLocalFile(str(text))])
    qtbot.waitUntil(lambda: queue.waiting == 3 and not shell.is_busy)
    mixed = _price(shell)
    if "paid" in keys:
        assert "about 1 cent" in mixed and mixed.endswith("The text of the images comes on top.")
    else:
        assert mixed == "Free"
    # A scan that is done has no price before it any more.
    for entry in queue.entries:
        entry.state = "done"
    assert _price(shell) == ""


@respx.mock
def test_a_used_up_free_day_is_no_longer_called_free(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    day = "limit: 20 requests per day. Please retry in 2h."

    def respond(request: httpx.Request) -> httpx.Response:
        if request.headers["x-goog-api-key"] == "a":
            return httpx.Response(429, json={"error": {"message": day}})
        return translate_all(request)

    gemini_route(respx, "translate").mock(side_effect=respond)
    use_ai(shell)
    connect(free="a", paid="b")
    shell.translation.source_document.setPlainText("Text")
    assert _price(shell).startswith("Free.") and shell.status.details == "Today: 0 of 20 requests"
    translate(shell, qtbot)
    assert _price(shell) == "Paid: about 1 cent"
    assert shell.text_cost == {
        "text": "paid, 0.3 cents",
        "brief": "0.3 cents",
        "paid": True,
    }
    assert item(shell, "ai_cost").isVisible()
    assert shell.status.details == "Today: $0.00 of $2.00"
    # It takes no room from the text, also in a narrow sheet with the notes beside it.
    for width in (1_100, 900, 640):
        shell.window.setWidth(width)
        QTest.qWait(50)
        sheet = item(shell, "result_pane").parentItem()
        assert item(shell, "result_pane").width() <= sheet.width() + 1, width
    # An edit takes the sign away with the translation it belongs to.
    shell.translation.source_document.setPlainText("Other")
    assert not item(shell, "ai_cost").isVisible()
    connect(free="a")
    assert _price(shell) == "No free requests are left today"


@respx.mock
def test_files_name_their_price_and_their_cost(
    shell: Shell, qtbot: QtBot, connect: Connect, tmp_path: Path
) -> None:
    gemini_route(respx, "translate").mock(side_effect=translate_all)
    paths = []
    for name in ("one", "two"):
        path = tmp_path / f"{name}.txt"
        path.write_text(f"Text {name}", encoding="utf-8")
        paths.append(QUrl.fromLocalFile(str(path)))
    open_page(shell, "files")
    use_ai(shell)
    connect(paid="b")
    shell.open_files(paths[:1])
    qtbot.waitUntil(lambda: shell.translation.can_translate)
    assert _price(shell) == "Paid: about 1 cent"
    click(shell, "file_translate")
    qtbot.waitUntil(lambda: shell.files.can_save)
    assert shell.files.cost == "paid, 0.3 cents"
    assert "0.3 cents" in _text(shell, "result_line")
    shell.files.unsaved = False
    shell.close_file()

    shell.open_files(paths)
    queue = shell.files.queue
    qtbot.waitUntil(lambda: queue.waiting == 2 and not shell.is_busy)
    assert _price(shell) == "Paid: about 1 cent, rarely 2"
    click(shell, "list_translate")
    qtbot.waitUntil(lambda: not queue.running and not shell.is_busy)
    words = [queue.describe(entry)["words"] for entry in queue.entries]
    assert words == ["Translated, not saved · paid, 0.3 cents"] * 2
    assert queue.cost == "0.7 cents" and _text(shell, "ai_price") == "Together: 0.7 cents"


@respx.mock
def test_a_skipped_part_does_not_hide_the_money(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    first, second = "One " * 2_900, "Two " * 2_900

    def respond(request: httpx.Request) -> httpx.Response:
        if "Two" in request.content.decode():
            return httpx.Response(400, json={"error": {"message": "scripted"}})
        return translate_all(request)

    gemini_route(respx, "translate").mock(side_effect=respond)
    use_ai(shell)
    connect(paid="b")
    shell.translation.source_document.setPlainText(f"{first}\n\n{second}")
    click(shell, "translate")
    qtbot.waitUntil(lambda: bool(shell.ai_problem))
    shell.answer_problem("skip")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert shell.text_cost["text"] == "paid, 0.3 cents"
    shell.translation.source_document.setPlainText("Other")
    assert not shell.text_cost


@respx.mock
def test_a_repeated_file_keeps_its_first_cost_and_a_cached_one_is_free(
    shell: Shell, qtbot: QtBot, connect: Connect, tmp_path: Path
) -> None:
    client = gemini_client(tmp_path, paid="b")
    job = TranslationJob(
        translator=client,
        request_delay=0,
        retry_policy=RetryPolicy(max_attempts=1),
        cache=TranslationCache(tmp_path / "cache.db"),
    )
    fails = [True]

    def respond(request: httpx.Request) -> httpx.Response:
        if "Two" in request.content.decode() and fails.pop() if fails else False:
            return httpx.Response(400, json={"error": {"message": "scripted"}})
        return translate_all(request)

    gemini_route(respx, "translate").mock(side_effect=respond)
    texts = {"one": "One " * 2_900 + "\n\n" + "Two " * 2_900, "again": "One " * 2_900}
    paths = []
    for name, text in texts.items():
        path = tmp_path / f"{name}.txt"
        path.write_text(text, encoding="utf-8")
        paths.append(QUrl.fromLocalFile(str(path)))
    open_page(shell, "files")
    use_ai(shell)
    shell.set_dlx_connection("AI is ready", job, select_job=lambda _options, _ai: job)
    shell.set_ai_prices(client, GeminiLimits())
    shell.open_files(paths)
    queue = shell.files.queue
    qtbot.waitUntil(lambda: queue.waiting == 2 and not shell.is_busy)
    click(shell, "list_translate")
    qtbot.waitUntil(lambda: not queue.running and not shell.is_busy)
    first, cached = queue.entries
    assert (first.state, cached.state) == ("failed", "done")
    assert queue.describe(cached)["words"] == "Translated, not saved · free, from the cache"
    assert queue.cost == "0.3 cents"
    shell.translate_again(first.key)
    qtbot.waitUntil(lambda: not queue.running and not shell.is_busy)
    assert queue.describe(first)["words"] == "Translated, not saved · paid, 0.7 cents"
    assert queue.cost == "0.7 cents"


def test_many_files_do_not_slow_every_signal(
    shell: Shell, connect: Connect, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    def count(lengths: object, options: object, **_flex: bool) -> PriceRange:
        calls.append(lengths)
        return PriceRange(0.01, 0.04)

    monkeypatch.setattr(ai_prices, "expected_price", count)
    parts = tuple((100 + number,) for number in range(50))
    monkeypatch.setattr(shell.prices, "_content", lambda: Content(parts))
    shell.prices.changed.emit()
    # A page without AI asks for no price at all.
    assert not calls
    use_ai(shell)
    connect(paid="b")
    for _ in range(20):
        shell.prices.changed.emit()
        assert shell.prices.price and shell.prices.deep_note and shell.prices.check_note
    assert len(calls) == 3 * len(parts)


def test_flex_changes_the_price_of_the_same_files(shell: Shell, tmp_path: Path) -> None:
    client = gemini_client(tmp_path, paid="b")
    shell.prices._content = lambda: Content(((12_000,), (12_000,)))
    open_page(shell, "files")
    use_ai(shell)
    prices = []
    for flex in (False, True):
        shell.set_ai_prices(client, GeminiLimits(flex_files=flex))
        prices.append(_price(shell))
    assert prices == ["Paid: about 9 cents, rarely 13", "Paid: about 5 cents, rarely 13"]


@respx.mock
def test_a_cancelled_text_without_a_request_names_no_cost(
    shell: Shell, qtbot: QtBot, connect: Connect
) -> None:
    gemini_route(respx, "translate").mock(side_effect=httpx.ConnectError("offline"))
    use_ai(shell)
    connect(paid="b")
    shell.translation.source_document.setPlainText("Text")
    click(shell, "translate")
    qtbot.waitUntil(lambda: bool(shell.ai_problem))
    shell.answer_problem("cancel")
    qtbot.waitUntil(lambda: not shell.is_busy)
    assert not shell.text_cost and shell.status.text == "Translation cancelled."


def test_the_counts_of_yesterday_are_read_again(
    shell: Shell, connect: Connect, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_ai(shell)
    connect(free="a")
    read: list[int] = []
    summary = GeminiTranslator.summary
    monkeypatch.setattr(GeminiTranslator, "summary", lambda self: read.append(1) or summary(self))
    shell.prices.refresh_old()
    assert not read
    shell.prices._read_at -= 3_600
    shell.prices.refresh_old()
    assert len(read) == 1 and 0 < shell.prices._timer.remainingTime() <= 86_402_000
