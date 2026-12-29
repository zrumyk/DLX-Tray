# DLX Tray

A desktop translator for Windows built with Python 3.12 and PySide6. DLX Tray translates
text and documents with bundled [DLX](https://github.com/OwO-Network/DLX) or the official DeepL API.
With your own key it can also translate with [Gemini AI](#gemini-ai).

> Download the latest Windows installer from the [Releases](https://github.com/zrumyk/DLX-Tray/releases) page.

![DLX Tray showing English input and Ukrainian output side by side](.github/screenshots/translation.png)

The screenshot shows an example translation. The features below describe
the development branch. See the [changelog](CHANGELOG.md) for released versions.

---

## Features

### Desktop integration and workflow
- Move between **Text**, **Files**, **Images**, **History**, **Saved**, **Glossaries**, **Settings**, and **About**
  in the title row of one window. `Ctrl+1` to `Ctrl+6` open the first six. Pages stay readable while a translation runs.
- Turn on **Translate while typing** to translate a short text after each pause. It is off by default,
  uses only DLX, and adds nothing to the history.
- Keep translations running in the Windows notification area when you close the window.
- Translate selected text from any Windows application in a popup using a configurable global
  shortcut (`Ctrl+C` twice by default, or `Ctrl+Shift+<letter>`).
  The popup opens beside the pointer and uses DLX. A text that is already in the target language goes to your second language.
  Insert the translation instead of the selected text, keep it with the star, or open it on the **Text** page.
- If a text on the **Text** page is already in the target language, the page says so and offers your second language.
  Nothing more is sent before you press the button.
- Pause the shortcuts from the tray icon, and choose apps in which they do nothing.
- Translate text on the screen in its place: press `Ctrl+Shift+Y` and select an area. The language of the text is found
  among 30, and you can choose it. The recognised text goes to DLX at once, unless the app is not sure about its language. PNG, JPG, and BMP images can be opened, dropped, or pasted, and nothing is sent before **Translate**. Their
  translation appears in the image, which can be enlarged. Recognition runs on your computer. The image is never sent, and it is
  saved only when you choose **Save…**.
- Use your own terms: a [glossary](#glossaries) puts them into translations from English and German to English,
  German, or Ukrainian, and a hint names the ones that are missing. Switch glossaries beside the language of the translation.
- Optionally start DLX Tray in the notification area when you sign in to Windows.
- Install for the current Windows user without administrator rights, with a Start menu shortcut
  and an optional desktop shortcut.
- See when a newer version is out and install it with **Update**. DLX Tray asks GitHub once a day, which
  Settings can turn off, and sends no texts, settings, or identifiers. Nothing is downloaded without a click.
- Choose **Light**, **Dark**, or **Follow Windows** (theme changes apply immediately), and restore
  window size, position, maximized state, and last selected languages on startup.
- Choose **English** or **Ukrainian** for the interface in Settings (applies on restart), with
  localized language pickers and detected-language labels.

### Translation engine, caching, and providers
- Translate in side-by-side editors with a movable border using **Translate** or **Ctrl+Enter**,
  stream chunks in order as they complete, swap languages/texts (including after **Auto-detect**),
  and cancel at any point while keeping completed work.
- Start and stop the bundled DLX server automatically on a free localhost port, start it again if it stops or hangs, with live startup
  and active-provider status in the status bar.
- In Settings, choose **DLX with DeepL API fallback**, **DLX only**, or **Official DeepL API
  only** as the backend for **DLX** mode.
- Split long input at paragraph, line, sentence, and word boundaries, preserving whitespace
  and line endings when reassembling the result. DLX requests use chunks of up to `1,500`
  UTF-16 code units.
- Reuse completed paragraph and file-segment translations from a local 30-day SQLite cache, share
  overlapping in-flight chunk requests, group neighbouring DLX texts (up to `1,500` units and `50`
  texts per request), and dispatch up to **2 concurrent DLX requests** while keeping preview output in strict input order.
- See a live countdown before scheduled retries, and **Continue**, **Skip**, or **Cancel** when a
  chunk exhausts automatic retries.
- Configure chunk size, inter-request delay, retry count, DLX concurrency, and official DeepL
  formality in Settings; store your DeepL API key in **Windows Credential Manager**.

### Documents, history, and diagnostics
- Translate up to 50 files (64 MB each, 300 MB together) one after the other. The list shows the state of each file, waits by itself
  when DLX limits the requests, and saves all translations into one folder without replacing anything. A `.pdf` with its own text
  becomes a `.docx` there. Save it alone for another format.
- Translate the text in the images of Word, PowerPoint, Excel, and PDF files with the tick **Translate images**. The images are read
  and drawn on this computer, and only their text is sent. Logos, vector drawings, animations, and unclear images stay as they are.
- Choose the format of the translated file beside **Save…**. Word, PowerPoint, PDF, subtitle, and Markdown files can also be
  saved as plain text, Excel workbooks cannot. The text of a Word file has no headers, footers, footnotes, or list numbers, and
  plain text has no images. A file with nothing but images keeps its own format only.
  Text boxes, form fields, footnotes, endnotes, and tracked insertions of a Word file are translated too, and insertions stay
  marked. Formulas, fields such as the contents, lists of choices, charts, and comments stay, and the page names them with their number.
- On the **Files** page, open or drag-and-drop `.txt` (encoding auto-detected, saved as UTF-8),
  `.docx` (preserving headings, lists, tables, headers, and footers), and text-layer `.pdf` files
  (reconstructing paragraphs across page breaks and exporting to `.docx` or `.txt`). With **Translate images** a scanned
  `.pdf` is saved as `.pdf` with translated pages. A `.pdf` with its own text keeps that text in the original language there, and
  the `.docx` has the whole translation with the images in their order. The images of an encrypted `.pdf`
  stay as they are, so an encrypted scan cannot be translated. A digital signature is no longer valid after a change.
  Presentations (`.pptx`) keep images, charts, animations, and links. Slides, tables, notes, and chart titles are
  translated, SmartArt and chart data are not. A paragraph takes the style of most of its letters, and a longer text can
  leave a small shape.
  Workbooks (`.xlsx`) keep formulas, formats, charts, and names. Text cells are translated. Sheet names, text boxes,
  comments, headers of Excel tables, pivot tables, and cells with a fixed list of choices are not. A cell that repeats
  such a label, a sheet name, or an active filter value stays too, because formulas can look for it. Excel recalculates
  the copy when it opens. A note warns if formulas contain words that they look for.
  Subtitles (`.srt`) keep their numbers, times, tags, and lines, and each subtitle is translated alone. Markdown
  (`.md`, `.markdown`) keeps code, addresses, HTML, and markup. A sentence is divided at bold text, links, and code,
  which can cost some grammar.
- Search saved text and file translations case-insensitively in SQLite history, reopen entries in
  the editors, delete individual items, clear history, or configure retention limits.
- Keep a finished translation of a file safe: the app asks when Setup or Windows closes it, and after a crash or a power cut the
  next start offers the file again.
- Take your glossaries, saved translations, settings and history to another computer with one [backup file](#backup).
- Keep a translation with the star. The **Saved** page has no entry limit, and clearing the history
  or turning it off does not affect it.
- Open **About** for version and license notices, or copy a privacy-filtered
  Markdown diagnostics report (timings, worker limit, request counts, local cache hits/misses,
  retry waits, and redacted log tail—never user text or credentials).

---

## Install

1. On Windows 10 version 1809 or later or Windows 11 x64, download the latest
   `DLX-Tray-Setup-X.Y.Z.exe` from [Releases](https://github.com/zrumyk/DLX-Tray/releases).
2. Run Setup for your Windows account. Select the desktop shortcut during setup if you want one.
3. Open **DLX Tray** from Start. Enter text, select a target language, and choose **Translate**
   or press **Ctrl+Enter**. With the default bundled DLX setup, wait for **DLX ready** before
   translating.

To upgrade, close DLX Tray and run the newer installer over your existing installation. Setup
preserves your settings, credentials, and translation history.

## Notification Area and Selection Shortcut

Close the window to keep DLX Tray running in the Windows notification area. Click the
icon or launch the app again to reopen the window. The icon's tooltip shows provider status and any
known DLX cooldown. Choose **Exit** from the icon's menu or **About → Exit DLX Tray** to quit.

The menu can also start a translation of a part of the screen and pause both shortcuts. During a pause other apps get the keys, and
the icon has a pause sign. The pause ends when you take it away or close the app.
To keep the shortcuts out of certain apps, for example a game, add them in **Settings → General → Ignore shortcuts in these apps**.
Only the file name of the program is kept. Apps from the Microsoft Store often share the name `applicationframehost.exe`.

Select text in another Windows app and press **Ctrl+C** twice quickly to translate it in a popup.
The shortcut copies the selection to the clipboard and translates it through DLX. The popup opens beside
the pointer, and the main window stays usable.

- The language of the text is detected. The translation goes into the target language of the **Text** page. Choose another
  one at the top of the popup to translate the same text again. The popup keeps it for the next texts and after a
  restart. The arrow beside it, which appears then, goes back to the language of the **Text** page.
- A text that is already in the target language goes to your second language, which takes two requests to DLX. At first
  that is English, or Ukrainian if English is the target. Choose another one in the popup, and it stays.
- While DLX starts or comes back, the text waits in the popup and is translated by itself when DLX is ready.
- The star keeps the translation in **Saved**, also when the history is off. Press it again to remove the translation.
- **Insert** replaces the selected text in the window it came from with the translation, without formatting. **Ctrl+Z** there brings the
  original back. If the program does not take the translation, for example because the window is closed or its program runs as administrator, the popup says why, and the
  translation is in the clipboard, unless another program is using it.
- **Open in Text** shows the text and its translation on the **Text** page and sends nothing. **Ctrl+Z** there brings back
  the text that was on the page.
- Press the shortcut again on another text, and the popup shows that one. Inside the popup it only copies.
- **Esc** closes the popup. Drag its first row to move it and its edges to resize it.

In **Settings → General**, set **Selection hotkey** to `Ctrl+Shift` plus a Latin letter (for example,
`Ctrl+Shift+K`), or clear the field to disable it. With such a shortcut the clipboard gets its earlier content back,
for example a text, a picture or files. **Ctrl+C** twice leaves the copied text there. Something that you copy meanwhile stays.

## Text from the Screen and Images

Press `Ctrl+Shift+Y` in any app and drag over the text. **Enter** takes the whole monitor and **Esc** cancels. An area
lies on one monitor. The recognised text is sent to DLX at once, and the translation appears over the same place:

| Action | Key |
|---|---|
| Show the original or the translation | **Space** |
| Copy the translation | **Ctrl+C** |
| Choose another language for the translation, for the screen only | **L** |
| Choose the language of the text, and read the same place again | **S** |
| Swap the two languages. A text that was read already is sent again only with **R** | **X** |
| Read the same place again | **R** |
| Correct the recognised text on the **Images** page | **Enter** |
| If the app is not sure about the language: read in the offered one / translate anyway | **Enter** / **K** |
| Close, also from another app | **Esc** |

An amber frame means that the recognition is uncertain. A shortened text appears in full under the pointer. The view is
a picture, so it does not follow a window that moves. While you select an area, **R** takes the last one again. Busy photos often give
no text, and a dense full screen takes some seconds. With "Official DeepL API only" the shortcut opens the **Images** page instead.

To translate an image:

1. Choose **Images → Capture the screen**, or open, drop, or paste an image. It is not read yet.
2. Choose **Translate** or press **Ctrl+Enter**. The text is read, sent, and its translation appears in the image.
   To check the text before it is sent, choose **Read the text** first and correct it.
3. Enlarge the image with the buttons or with `Ctrl` and the wheel, and drag it to move it.
4. Choose **Save…** to keep the translated image as PNG or JPG in its full size, or **Copy text** to copy only the translated text.

**Show text** opens the recognised text and its translation beside the image. After a correction choose **Translate** again. A paragraph
that you delete stays as it was in the image. Text without a place in the image is translated beside it only.

**Automatic** finds the language of the text among the 30 that the app can read. Close relatives, such as Norwegian and Danish, can be
mixed up, and a short or blurred text can be too little. If the app is not sure, it says so and sends nothing. Then choose the language,
and the same image is read again, or use the text as it is. You can choose the language or swap the two at any time. Recognition uses
[Tesseract](https://github.com/tesseract-ocr/tesseract) and makes mistakes: `Ґ` can become `Г`, and letters of 14 pixels or
less are harder in Arabic, Chinese, and Japanese. Photos may work, without a promise. Handwriting does not.
Change or clear the shortcut in **Settings → General → Screen capture hotkey**.

## Glossaries

Open the **Glossaries** page to create a glossary or to exchange it as a CSV or TSV file. Files use UTF-8 and the headers `source_term` and
`target_term`. Optional headers are `pos`, `notes`, and `priority`. The switch of a glossary keeps it in use until you stop it, one for each pair of languages.
A new or imported glossary is used at once, unless another one is in use for its languages or **Auto-detect** would then only hint at terms.

The button beside the language of the translation shows which glossary is in use. There you can choose another one, add a term, and see
whether your terms go into the text. **Use glossaries** switches all of them off and on. No change sends anything. If the text would now be
sent with other terms, **Translate again** appears (**Translate** on the **Images** page).

| Translation | What happens to your terms |
|---|---|
| From English or German to English, German, or Ukrainian | DLX gets them inside the text and puts them into the right form |
| Other languages, terms in the plural, and the official DeepL API | A hint names the terms that the translation lacks |

DLX can still choose another word, so the hint also appears there. Files and the screen show one line instead of the list. Choose the source
language by hand if you can. With **Auto-detect**, terms go into the text only if one glossary in use has this target language and a fixed
source language, and translation while typing only shows the hint.

## Backup

**Settings → Backup → Make a backup…** writes one `.dlxbackup` file with your glossaries, saved translations and settings, and with
the history if you tick it. The file is not encrypted, so anyone who has it can read the texts. Keys and tokens are never in it.
The place of the window and the start with Windows belong to one computer and stay out too.

**Restore a backup…** checks the whole file and shows what is in it first:

- **Merge** adds what is missing. Your settings stay. A glossary with the same name but other terms is added under a new name.
- **Replace** puts the backup in the place of the present glossaries, saved translations and settings, and of the history if the
  file has one.

DLX Tray then starts again. If anything goes wrong on the way, all data stays as it was. For 7 days **Go back** in the same place returns
to the data from before the last restore, and new history stays. The copies for that lie in the profile, in the folder `restore`. They go
after the 7 days or when you clear the history. An older version of DLX Tray can refuse a backup of a newer one.

## Start with Windows

In the installed app, turn on **Start DLX Tray when I sign in to Windows** in Settings and save.
Clear the checkbox and save to remove the startup entry. Windows can also disable the entry under
**Settings → Apps → Startup**.

---

## Gemini AI

> AI needs version 4.9.0 or later. Versions from 3.1.1 to 4.8.0 show it as "Coming soon".

AI uses Google Gemini with your own keys. Enter them in **Settings → Gemini AI** and select
**Check the keys**. They are kept in Windows Credential Manager, and the app asks Google directly.

![DLX Tray with AI: a literary translation, the words that have notes, and the notes beside them](.github/screenshots/ai.png)

The picture shows an invented example.

- **A free key** comes from a Google project without billing. Google may use your texts to improve its
  products, and people may read them, so keep personal and confidential texts away from it. In the
  EEA, Switzerland and the United Kingdom use only a paid key. A key from a project with billing does
  not belong here: Google would charge it, and the app would count it as free.
- **A paid key** comes from another project with billing. You pay Google, and Google does not use your texts
  to improve its products.

- **Standard or AI.** Choose **AI** above a text or above your files. **Text** and **Files** have their own switch,
  style, and notes, and a sign beside the name of the page shows where AI is on. Every start begins with **Standard**.
  With AI on, a switch, a style, or a language sends nothing. Only **Translate** and **Find terms…** do. The **Text** page
  keeps the last translation of both services, so you can compare them. The **Images** page, the screen view, the popup, and
  translation while typing work without AI. **Open in AI** in the popup puts the selected text on the **Text** page and waits for **Translate**.
- **What Google gets**: the text, the terms of your glossaries that fit it, what you wrote about the text, and the reviewed
  terms and brief of a document. With **Translate images** it also gets the text of the images in a file.
  It gets no file, no image, and no file name.
- **To stop**, choose **Standard**. To remove a key, clear its field in Settings and save.
- **The price.** Beside **Translate** stands what the text usually costs with the paid key and what it rarely reaches, or
  **Free** if you have only a free one.
  It is an estimate from the length and your choices. The text of images in a file comes on top. A scan has no other text, so with a paid key the app says that the price is known after its text is read. The translation then says which key has answered and what it cost.
  "Up to" means that Google may have charged for a request that brought no answer.
- **While you wait**, fine waves move on the sheet and the app names the key that works. A gold thread in the waves stands for
  the paid key. If something stops AI, the sheet says why and offers what helps. The finished part stays, and nothing is
  sent again without your click.
- **Both keys.** The free key goes first. Google allows it 5 requests a minute and 20 a day for this model (December
  2026). The app waits for a short pause, and otherwise the paid key takes over until the free one works again. It also
  takes over when the free plan is overloaded or does not answer: after 20 seconds for a text, 30 with **More careful**, up to 90 for a long one,
  and after 90 seconds for a file. If the paid key has no money, the app stays with the free one.
- **Spend limit.** The app counts every request of the paid key and sends none that is expected to pass $2 a day or $10
  a month. Settings can change both. A single unusual answer can cost up to three times what the app expects. It counts with the prices of 26 December 2026 and does not see other programs, so set a
  limit in the Google project as well. **Settings → Gemini AI** shows requests, tokens and dollars for each key.
- **Files for half the price.** With this option in Settings, files on the paid key use the Flex requests of Google. An
  answer can take 1 to 15 minutes, and Google can refuse it when it is busy.
- **Context blocks.** A request holds up to 12,000 UTF-16 units, and up to three run at once. **More
  careful** in **More** lets the model think longer and is off again after a restart. It uses up to 8,000 units and two requests at once, and usually costs
  about twice as much, sometimes more for a neutral text. Results appear in the order of the source.
- **Six styles.** Choose Neutral, Literary, Academic, Journalistic, Official, or Literal. Under **More**, say what the
  text is about: the period, the field, or the readers.

### Terms and notes

- **Document terminology.** AI applies the same [glossaries](#glossaries). A glossary with automatic source detection
  can be used with any source language.
- **Terms of the document.** Open a file or enter a text, then choose **More → Find terms…**. This is a request of its own.
  Edit the document brief and suggested
  terms, including their parts of speech and sense notes. Save reviewed terms to a glossary if
  you want to reuse them, then choose **Translate** to apply the brief and match glossary terms
  in their inflected forms.
- **Editorial check.** Under **More**, let a second request look for mistakes in the translation and repair them. It costs extra
  and is off again after a restart.
- **Notes.** Turn on **Notes** before you translate to get explanations of idioms, alternatives, and grammar. A wavy line marks
  the words that a note explains, and a sign stands beside a paragraph if the note is about all of it. A click there or in the
  list shows the other one. A translated file has its notes behind **Notes: 3**, and a Word file can be saved with them as
  comments. A translation that you open from **History** still has its notes.

## FAQ

### What should I do if DLX returns HTTP 429?

HTTP 429 means DLX is rate-limited. Tray waits before retrying and shows the retry delay in the
status bar. You can cancel and keep any translation that already finished. With **DLX with DeepL
API fallback**, the main window can continue through the official DeepL API if a key is configured.
The selection popup shows the DLX cooldown.

### What should I do if DLX does not start?

DLX Tray tries three more times by itself, after 2, 10 and 30 seconds, also if DLX stops or hangs later. Then **Start DLX** appears in the status bar
of every page without AI. If the button does not help, check whether an antivirus blocks or has quarantined `deeplx.exe`, or install DLX Tray again over the present installation.
Your settings and history stay.

### Why is Windows warning me about the installer?

Microsoft Defender SmartScreen may warn about a downloaded installer with an unfamiliar reputation.
Verify that the download came from the official DLX Tray Releases page before opening it.

### Where do I enter my DeepL API key?

A DeepL API Free or Pro key is optional. Open **Settings → Translation service**, enter it in **DeepL API key**, choose
**Test key**, then **Save**. The test checks the key without sending translation text. Tray saves
the key in Windows Credential Manager. To remove it, clear the field and save again.

Choose **Official DeepL API only** under **DLX mode backend** to use your key for main-window
text and file translations in **DLX** mode. Choose **DLX with DeepL API fallback** to use
the key when DLX is rate-limited or unavailable.

![Settings page with the DeepL API key field and Test key button](.github/screenshots/settings.png)

---

## Build from Source

Requirements: Windows 10 version 1809 or later or Windows 11 x64, Python 3.12,
[uv](https://docs.astral.sh/uv/).

```powershell
git clone https://github.com/zrumyk/DLX-Tray.git
cd DLX-Tray
uv sync --locked
uv run python scripts/fetch_deeplx.py   # builds the pinned DLX binary into vendor/ on first run
uv run python scripts/fetch_ocr_models.py   # downloads the pinned language models (99 MB)
uv run dlx-tray
```

To package the desktop app from source, run `.\scripts\build.ps1` in PowerShell. Open
`dist/DLX Tray/DLX Tray.exe` and keep the entire `dist/DLX Tray` folder together when moving it.

The bundled server is built from the [DLX fork at `177f235`](https://github.com/zrumyk/DLX/commit/177f2355274295a6bee35feaccc27fe06fbd1fa1).
On 27 November 2026, a locally built installer translated **Hello** to **Привіт** in a clean
Windows Sandbox. Tray showed **Provider: DLX** and completed the translation in one request with no
API key or external server configured. Long-file translation and export were tested separately with
a local test server.

Quality gates and development commands:

```powershell
uv run pytest            # unit & Qt tests (network tests skipped; run with -m live)
uv run pytest --cov      # >= 85% branch coverage gate for the layers without Qt
uv run pytest -k performance
uv run --isolated --no-dev --with pip-licenses python scripts/check_licenses.py
uv run ruff check --fix  # lint
uv run ruff format       # format
uv run pyright           # standard static type check
uv run pre-commit install
```

### Configuration

Copy `.env.example` to `.env` for local development. The app loads preferences from
`%APPDATA%\DLX Tray\settings.json` and applies `DLX_*` development overrides. Set `DLX_DEEPLX_URL`
and, if required, `DLX_DEEPLX_TOKEN` to use an external DLX server.

For official DeepL API fallback, save a key in Settings (stored in Windows Credential Manager) or
set `DLX_DEEPL_API_KEY` in the process environment or local `.env` during development. Non-empty
process environment variables take precedence over `.env`; when unset or blank, Tray uses the
credential stored in Windows Credential Manager.

`DLX_TERM_EXTRACTION_BUDGET` sets the sample limit for Pass 1 in UTF-16 code units. The default
and maximum are 45,000.

---

## Roadmap

| Version | Status | Scope |
|---|---|---|
| `0.1.0` | Completed | Project skeleton, tooling, CI |
| `0.2.0` | Completed | UTF-16 chunker, DLX client & process manager, pipeline, local settings & logs |
| `0.3.0` | Completed | Main window: languages, streaming progress, cancel, automatic DLX startup |
| `0.4.0` | Completed | Official DeepL API fallback, error recovery dialog, Credential Manager storage |
| `0.5.0` | Completed | Settings dialog, themes, saved window geometry and language selections |
| `0.6.0` | Completed | `.txt`, `.docx`, and `.pdf` document translation and export |
| `0.7.0` | Completed | Local SQLite translation history and search |
| `0.8.0` | Completed | Ukrainian and English UI localization |
| `0.9.0` | Completed | PyInstaller packaging, Inno Setup installer, and GitHub Releases |
| `1.0.0` | Completed | First stable release with audited bundled DLX, About dialog, and diagnostics |
| `2.0.0` | **Released** | Segment cache, 2-worker DLX concurrency, provider selection, visible retry waits, system tray, `Ctrl+C,C` global hotkey, and optional Windows autostart |
| `3.0.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v3.0.0) | Hybrid pipeline, philological registers and notes, two-pass glossaries, DOCX comments, and Cloud AI proxy |
| `3.1.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v3.1.0) | DLX and AI modes, document briefs, weighted AI quotas, context-aware caching, cross-page PDF paragraphs, AI Word hyperlinks, and optional editorial review |
| `3.1.1` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v3.1.1) | Empty DLX answers retried, clearer diagnostics, and AI shown as coming soon |
| `3.2.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v3.2.0) | Short paragraphs grouped into fewer DLX requests, request counts in diagnostics, and a faster editor for long text |
| `4.0.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.0.0) | New interface with separate pages for text, files, history, glossaries, and settings, with keyboard and screen reader support |
| `4.1.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.1.0) | Translation while typing and saved translations with a star |
| `4.2.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.2.0) | Updates from inside the app |
| `4.3.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.3.0) | Text from the screen and from images |
| `4.4.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.4.0) | Translation over the screen, and SRT, Markdown, PPTX, and XLSX files |
| `4.5.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.5.0) | Glossaries with DLX, language choice and repeat over the screen, and translation in opened images |
| `4.6.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.6.0) | New interface with the pages at the top, glossaries beside the text, files as drawings with a choice of format, and translated images that can be saved |
| `4.7.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.7.0) | Unsaved translations survive a shutdown, all text of Word files, the language of text in images, a backup, and a new look of Setup |
| `4.8.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.8.0) | Several files at once, and translated text in the images of Word, PowerPoint, Excel, and PDF files |
| `4.9.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.9.0) | AI with your own Gemini keys: six styles, notes beside the translation, the price before the click, and limits for the money |
| `4.9.1` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.9.1) | DLX starts again by itself after a failure, **Start DLX** in the status bar, and words for the price of a scan |
| `4.10.0` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.10.0) | A popup beside the pointer with a choice of language, a pause for the shortcuts, and apps without shortcuts |
| `4.10.1` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.10.1) | A minimized window stays in the taskbar, and the app says when a stored key cannot be read |
| `4.10.2` | [Released](https://github.com/zrumyk/DLX-Tray/releases/tag/v4.10.2) | DLX that hangs is started again, and the popup waits until DLX is ready |
| `4.11.0` | [Installer availability](https://github.com/zrumyk/DLX-Tray/releases) | A translation inserted instead of the selected text, a language, a star, and **Open in Text** in the popup, a second language on the **Text** page, and a clipboard that keeps its content |

See [CHANGELOG.md](CHANGELOG.md) for what changed in each published version.

## Disclaimer

This is a personal, non-commercial project. It is **not** affiliated with, endorsed by or sponsored
by DeepL SE. "DeepL" is a trademark of DeepL SE. DLX talks to DeepL's free web service in a way
DeepL does not officially support. It may stop working at any time, it is rate limited, and using it
may conflict with DeepL's terms of service. Use at your own risk.

## License

[MIT](LICENSE). DLX is distributed under its own MIT license. The installer contains Tesseract and its language models
under the Apache License 2.0, and PDFium under BSD-3-Clause and Apache 2.0. The licenses of their libraries are in the installation
folder, in `_internal/tesserocr-licenses` and `_internal/pypdfium2-licenses`.
