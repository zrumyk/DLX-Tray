# Changelog

All notable changes to DLX Tray are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [4.11.0] - 2026-12-29

### Added
- **The popup has its own language.** The language you choose in the popup stays for the next texts and after a restart. Until you choose one, the popup follows the **Text** page, and an arrow beside the language takes it back there.
- **Save a translation in the popup.** The star at the top of the popup keeps the translation in **Saved** and removes it again, also when the history is off.
- **Open in Text.** The popup hands its text, translation, and languages over to the **Text** page. Nothing is sent again, and no Gemini key is needed. **Ctrl+Z** there brings back the text you were working on.
- **Insert the translation instead of the selected text.** One button in the popup brings the window that the text came from back to the front and replaces the selection there, as plain text. **Ctrl+Z** there brings the original back, and the clipboard gets its earlier content back once the program has taken the translation.
  If the window is closed, does not come to the front, or belongs to a program that runs as administrator, or if the program does not take the translation, the popup stays, says why, and leaves the translation in the clipboard, unless another program is using it.
- **A second language on the Text page.** If your text is already in the target language, the page says so instead of only "Translation complete." One button translates it into your second language, the same one as in the popup, and makes that the target language. Nothing more is sent before you press it. This also works with AI and while you type.

### Changed
- **The shortcut no longer takes your clipboard.** With `Ctrl+Shift` plus a letter as the selection hotkey, the clipboard gets its earlier content back, for example a text, a picture, or files, also if nothing could be translated. Something you copy meanwhile stays, and the clipboard history of Windows is asked not to keep the returned content a second time. `Ctrl+C` twice still leaves the copied text in the clipboard.
- If the detected language does not fit into the first row of the popup, it stands in a line below.

### Fixed
- The selection hotkey also accepts a copy from a part of the window that belongs to another process, as in apps that show their content with a built-in browser.
- **The app no longer gets stuck when the update window does not appear.** Before, the update buttons did nothing then, and the app could not be closed. Now the app says so after 2 seconds, the buttons work again, and the log records what is known about the cause.

## [4.10.2] - 2026-12-28

### Changed
- **The popup waits for DLX.** A text that you select while DLX starts or comes back is translated by itself as soon as DLX is ready. Meanwhile you can select another text, choose another language, or close the popup.

### Fixed
- **DLX that hangs is started again.** If a translation gets no answer, the app asks DLX on your computer for a sign of life. If there is none within 5 seconds, it starts DLX again, and the translation goes on after its finished part while it has retries left. If only DeepL is slow, DLX is left alone.

## [4.10.1] - 2026-12-27

### Changed
- A minimized window stays in the taskbar. Only closing it hides it beside the clock.

### Fixed
- `Win+D` and a click on the taskbar icon no longer make the window disappear.
- The app says when Windows does not hand out a stored key and tries again when you open Settings. Before, it looked as if there were no key.
- If settings cannot be saved, a newly entered Gemini key is no longer lost when the earlier one could not be read.
- The log says when a key was found, stored, or removed, without the key itself.

## [4.10.0] - 2026-12-27

### Added
- **A better popup for selected text.** It opens beside the pointer, always wholly on that screen, and grows with the text. The main window stays usable.
  Choose another language in the popup to translate the same text again, press the shortcut on another text to replace it, and use **Try again** after a problem.
- A selected text that is already in the target language goes to your second language: the last one you chose for this in the popup, at first English. That takes two requests to DLX.
- **A useful menu of the tray icon.** It starts a translation of a part of the screen and pauses both shortcuts. The icon and its tooltip show the pause.
- **Apps without shortcuts.** Choose in **Settings → General** in which apps the shortcuts do nothing. The list is in the backup.

### Changed
- The popup detects the language of the text and no longer uses the source language of the main window.

### Removed
- The self-hosted Cloud AI server is no longer in the source code. The app has not used it since AI works with your own Gemini key.

## [4.9.1] - 2026-12-27

### Added
- **DLX comes back by itself.** If DLX does not start or stops while the app is open, the app starts it again up to three times, after 2, 10 and 30 seconds. The finished part of a translation stays.
  If that does not help, **Start DLX** appears in the status bar. Until then a new translation waits, also with **DLX with DeepL API fallback**, so your DeepL key is not used for a short failure. A list of files waits too and then goes on.
- **A scan says what it costs.** With AI and only a free key it says **Free**. With a paid key it says that the price is known after its text is read, also in a list.

### Fixed
- The status bar no longer says **DLX ready** when DLX has stopped.

## [4.9.0] - 2026-12-27

### Added
- **AI is back.** Choose **AI** above a text or above your files to translate with Gemini in six styles, with notes, document terms and an editorial check. **Text** and **Files** have their own switch and their own style, and the sign **AI** beside the name of a page shows where it is on. DLX stays the default at every start, and nothing goes to Google without your key. The **Images** page works without AI for now. In a file with **Translate images**, AI also gets the text of the images, but not the images.
- **Your own Gemini keys**, a free and a paid one, in **Settings → Gemini AI**. The free key goes first. The paid one takes over when the free one has reached its limit, is overloaded or does not answer, for a text after about 20 seconds, or 30 with **More careful**, and later for a long one.
  Google may use what you send with a free key, so keep confidential texts away from it. In the EEA, Switzerland and the United Kingdom use only a paid key.
- **The price before the click**: beside **Translate** stands what the text usually costs with the paid key and what it rarely reaches, or that it is free. After it the translation says which key answered and what it cost, for files too.
  The text of images in a file is not in the price before the click, and a scan shows none.
- **AI says what it waits for** and which key works. If something stops it, the reason stands on the sheet with the button that helps, such as the standard translation or another try, and the finished part stays.
- **AI looks like itself**: a plum sheet with a pattern of fine waves, as on a banknote. The waves move only while AI works, and a gold thread joins them when the paid key does. They stand still if Windows shows no animations.
- **Two translations of one text**: the switch between **Standard** and **AI** brings back the other one without a new request, so you can compare them.
- **Notes beside the translation**: with **Notes** on, a wavy line marks the words that a note explains, and a click there or in the list shows the other one. A translated file has its notes behind **Notes: 3**.
- The sign **AI** marks its translations in **History** and **Saved**.
- **Open in AI** is back in the popup of a selected text once a key is saved. It puts the text on the **Text** page and sends nothing.
- **Limits for the money**: $2 a day and $10 a month for the paid key at first. Settings shows the requests, tokens and dollars of each key, and can send files at half the price if you accept a longer wait.

### Changed
- AI uses one model, Gemini Helium. In our tests the styles cost about 56% less than before and the careful mode about 47% less.
- The keys take the place of the address and the token of a server. The address leaves the settings with the next save.
  An old token stays in Windows Credential Manager as `DLX Tray Cloud`, is not read any more and can be deleted there.

## [4.8.0] - 2026-12-26

### Added
- **Several files at once**: drop them on the window or choose them together, up to 50 files and 300 MB. The app translates them one after the other and shows the state of each one.
  When DLX limits the requests, the queue waits and goes on by itself. Another error ends only its own file, which you can try again.
  If DLX does not answer for long, the queue stops and keeps the rest for **Go on**.
- **Save all…** asks once for a folder. Nothing there is replaced: a name that is taken gets a number. The question before an exit and the copies for the next start cover all files.
- **Text in the images of Word, PowerPoint and Excel files**: tick **Translate images** on **Files**. The translation is drawn in the place of the old text, and the picture keeps its place, size and format.
  Logos, drawings in EMF, WMF or SVG, animations and images that are hard to read stay as they are, and **Details** counts them. The images stay on your computer, only their text is sent.
  A file with nothing but images can be opened now too.
- **Scanned PDF files**: with the same tick a scan is saved as a PDF with translated pages. A PDF with a text of its own gets translated images too, or a DOCX with the whole translation and the images in their order.
  The rest of the PDF stays byte for byte as it was, so its own text keeps the original language.
  The images of an encrypted PDF stay as they are, so an encrypted scan cannot be translated. A digital signature is no longer valid after a change.

## [4.7.0] - 2026-12-25

### Added
- **An unsaved translation of a file is no longer lost** when Setup or Windows closes the app, also from the tray. The app asks first, and Windows shows why it waits. A copy of the finished file stays in
  the profile until it is saved or discarded, so the next start offers it even after a crash or a power cut.
- **A backup**: **Settings → Backup** writes one file with the glossaries, saved translations and settings, and with the history if you want. It brings them to another computer, adds them to the data there
  or takes its place. You can go back for 7 days. Keys and tokens are never in the file.
- **More text of a Word file is translated**: text boxes, form fields, footnotes, endnotes, tracked insertions, moved text and links made with fields. Before, a paragraph with a page break, a soft hyphen or
  the mark of a note in the wrong place could stay in the original language without a word.
- **The language of a text on the screen or in an image** is found among 30 languages, not only Ukrainian, English and German. If the app is not sure, it says so, sends nothing and lets you choose.
  The same place is then read again.
- Over the screen you can choose the language of the text (**S**) and swap the languages (**X**) at any time. A chosen language stays for the next text, a swap does not. **Images** has the button to swap too.
- **Files** names what cannot be translated and how much of it there is, for example formulas, comments or charts. **Details** says why.

### Changed
- An exit with an unsaved file offers **Save…** beside **Close without saving**.
- **Setup has the look of the app**: its colours, its icon and a picture, in the light or the dark theme that Windows uses. Its texts are shorter in both languages. The window of an update and
  the uninstaller look the same.

### Fixed
- The app could freeze in rare cases at the end of a translation, a saved file or another task.

## [4.6.0] - 2026-12-24

### Changed
- **The pages stand at the top**, in the row of the window buttons, and the sidebar is gone. The free part of the row moves the window. In a narrow window
  the names become icons with tooltips. **Settings** and **About** are at the right, and a new version appears beside them.
- New colours in the light and the dark theme.
- **Two sheets** show the text and its translation. The language is the heading of its sheet, and the detected language stands there too. The reading text is larger.
- **Translate while typing** is a switch beside **Translate**. The count of the characters stands above it, together with every note about the translation while typing.
  It no longer names chunks, segments or paragraphs.
- The progress and **Cancel** appear under the translation, in the place of its buttons.
- The star is named **Add to Saved**.
- The buttons of all dialogs have one order: **Cancel** first, and the action at the right. Actions that lose something are red.
- **About** has two cards, and an update can be started there. The small window for a selection names its language, and tooltips follow the theme of the app.
- **AI** is named only in the settings until it returns.
- The cursor in the text is as high as the letters and no longer crosses the hint of an empty field.
- **Files** shows a file as a large drawing of its kind instead of its text. The drawing of the translation fills with the real progress. With the history on, the text can still be read and copied there.
- **Images** shows the picture on the whole page. A new picture is not read by itself: **Translate** reads and translates it, and **Read the text** only shows its text, which can be corrected.
  **Show text** opens the text and its translation beside the picture. Another language of the text is used with the next **Translate** or **Read the text**.
- Why a file could not be opened or saved, skipped parts and formulas stand on the page.
- **History**, **Saved** and **Glossaries** have clearer lists. A page without entries offers the first step, and a search without matches can be cleared.
- Every glossary has its own switch in the list, and `Space` does the same there. A row that would replace another glossary says so before the click.
- The table on **Glossaries** shows the term, its equivalent and the note. The part of speech and the priority are in the editor.
- A new or imported glossary is used at once, unless another one is in use for its languages or **Auto-detect** would then only hint at terms.

### Added
- **Small animations**: the mark of the page moves, panels open softly, a file appears, and **Copy** says that it has copied. They follow the setting of Windows and delay nothing.
- **The glossary stands beside the language** of the translation. Its button shows which one is in use. There you can choose another one, add a term,
  and see whether the terms are put into the text or why there is only a hint.
- **Use glossaries** switches all of them off and on everywhere. The choice is kept, also after a restart.
- **Translated with other terms** appears under a translation when the glossaries in use would now give another text. Nothing is sent until you press **Translate again**, or **Translate** on **Images**.
- **A translated image can be saved** as PNG or JPG in its full size.
- **Images can be enlarged and moved**, with the buttons, the wheel and `Ctrl`, `Ctrl` with `+`, `-` and `0`, the mouse and the arrow keys.
- The target language stands on **Images** too. Choosing it sends nothing. With **Translate while typing** on, the draft on **Text** is translated into it
  when you return there.
- **The format of a translated file** can be chosen beside **Save…**. Word, PowerPoint, subtitles and Markdown can also be saved as plain text.
  Headers, footers, footnotes and the numbers of lists stay out of the text of a Word file. Its text boxes, content controls and tracked insertions
  are not translated and appear in the original language. Excel workbooks have no plain text.
- **Show in folder** opens the folder of a saved translation. Another language or other terms offer **Translate again** on **Files** too.
- A cross clears the text and its translation. `Ctrl+Z` brings the text back.
- `Ctrl+1` to `Ctrl+6` open the pages. In the row of the pages Tab stops once, and the arrow keys, Home and End move between the entries.

## [4.5.0] - 2026-12-24

### Added
- **Glossaries work without AI.** From English and German to English, German, or Ukrainian, DLX gets your terms and puts them into the
  right form. This works for texts, translation while typing, the selection, files, and the screen. With **Auto-detect**, translation while typing only shows the hint.
- **Use** on the **Glossaries** page keeps a glossary in use until you stop it, one for each pair of languages, also after a restart. A tick marks it in
  the list, and the page says whether its terms go into the text or only appear as a hint. After the update no glossary is in use.
- **Translation over opened images**: after you check the text on the **Images** page, press **Translate**. The translation appears in the image, and its text stands
  beside it. **Show original**, **To the text**, **Copy**, and **To “Text”** are one press away. Paragraphs that you delete stay as they were in the image.
- A hint under the translation names the glossary terms that are not in it, with a button to copy each one. For other languages and for terms in the plural
  you only get the hint. Files and the screen say that some terms were not used.
- **Another language over the screen**: choose it on the bar or with L. The recognised text is translated again without a new reading. The choice is remembered for the
  screen only. Until the new translation arrives, the old one stays.
- **R reads the same place again**, for example after a subtitle has changed. While you select an area, R takes the last one. It works in every
  keyboard layout. If the monitor is gone or has changed, the app says so.

### Changed
- The translation of an image no longer replaces the text on the **Text** page. Press **To “Text”** to open it there.
- Buttons and text on coloured areas of an image are found more often. Reading a photo can take about 2 seconds longer.
- A large area of the screen with much text is read more than twice as fast, and needs more memory for that moment. A line that runs under two columns is no longer cut off.

## [4.4.0] - 2026-12-24

### Added
- **Translation over the screen**: press `Ctrl+Shift+Y` in any app and select an area. The translation appears in the same
  place, in the size and colours of the old text. **Original**, **Copy**, and **Edit** are one press away, and Escape closes
  the view at any moment. The appearance follows your theme and the animation setting of Windows.
- An uncertain recognition gets an amber frame and marks under the text. Text that does not fit is shortened and appears
  in full under the pointer.
- **SRT** subtitles and **Markdown** documents on the **Files** page. Numbers, times, tags, code, links, HTML, and markup
  stay as they were.
- **PPTX** presentations: slides, tables, notes, and chart titles are translated. Images, charts, animations, and links stay.
- **XLSX** workbooks: text cells are translated. Formulas, formats, charts, and names stay, and a note warns if formulas
  contain words that they look for in the cells.

### Changed
- After `Ctrl+Shift+Y` the recognised text goes to DLX at once, without a review. The image still never leaves your
  computer and is not saved. The button, opened files, and pasted images on the **Images** page keep the review, and so does
  the shortcut in the "Official DeepL API only" mode.

## [4.3.0] - 2026-12-23

### Added
- **Images** page: translate text from the screen or from an image. Press **Capture the screen** or `Ctrl+Shift+Y` in any
  app and select an area, or open, drop, or paste a PNG, JPG, or BMP image. You see the recognised text beside the
  image, correct it, and press **Translate**. Nothing is sent before that. Escape cancels at any step.
- The text is recognised on your computer. The image is neither saved nor sent. Logs and diagnostics get technical
  details, such as its size, the number of lines, the confidence, the time, and the type of an error, never the text or a
  file name.
- Recognition works for every source language of DLX. **Automatic** reads Ukrainian, English, and German. Choose other
  languages above the image. An uncertain result shows a warning. Photos and small Arabic, Chinese, and Japanese text
  can contain more errors, and handwriting is not supported.
- **Screen capture hotkey** in **Settings**. It stays off if you already use `Ctrl+Shift+Y` for the selection.

### Changed
- The installer is larger because it contains the text recognition and its language files.

### Fixed
- A selection hotkey of `Ctrl+Shift` plus a letter no longer switches the keyboard layout when Windows uses `Ctrl+Shift`
  for that.

## [4.2.0] - 2026-12-23

### Added
- **Updates from the app.** When a newer version is on GitHub, a button with its number appears above **Settings**. It
  tells what is new and can update DLX Tray: it downloads the installer, checks its SHA-256, closes the app, installs
  the new version, and opens it again. Nothing is downloaded or installed before you press **Update**, and an unsaved
  file translation is asked about first.
- **Check for updates** on the **About** page. DLX Tray also checks once a day by itself, which you can turn off in
  **Settings**. The request contains no texts, settings, or identifiers, but GitHub sees your IP address.

### Changed
- A click no longer draws a frame around a control. The frame appears after **Tab** and shows where you are when you use
  the keyboard.

## [4.1.0] - 2026-12-23

### Added
- **Translate while typing** on the **Text** page. It is off by default. When it is on, a text that fits one
  DLX request is sent after each pause in typing, and you can go on editing. It uses only DLX, never your DeepL API
  key, and adds nothing to the history. It pauses during a rate limit. Longer texts still need **Translate**.
- **Saved** translations. The star next to a translation or a history entry keeps it on the new **Saved** page, where
  you can search, open, and delete it. Saved translations stay on your computer, have no limit, and survive
  **Clear all** in the history. They also work with the history turned off.

### Changed
- The history database has a new format. Updating keeps every entry, but DLX Tray 3.0.0 to 4.0.0 cannot open
  the history any more if you go back to one of them.

### Fixed
- Typing in a very long text is about twice as fast.
- Screen readers get a description of the **DeepL API key** field.

## [4.0.0] - 2026-12-23

### Added
- A new interface with a sidebar for **Text**, **Files**, **History**, **Glossaries**, **Settings**, and
  **About**. You can look through the pages while a translation runs.
- Text and a file each have their own page, so opening a file no longer replaces the text you typed.
- Every page works with the keyboard, gives screen readers a name for each control, and follows the
  Windows contrast themes.

### Changed
- The menu bar is gone. **Copy diagnostics** and **Exit DLX Tray** are on the **About** page, and
  **Exit** stays in the notification area menu.
- History, glossaries, and settings open in the main window instead of separate dialogs.
- Settings asks before unsaved changes are dropped when you leave the page or exit.
- Open and save dialogs are now always the Windows ones, so their buttons follow the language of
  Windows.
- Selected text can no longer be dragged out of the editors with the mouse, and the single-letter
  **Alt** shortcuts of the old menus and dialogs are gone. Use copy and paste and **Tab** instead.
- The **Glossaries** page explains that glossaries work only in AI mode.

### Fixed
- The DLX cooldown countdown no longer starts one second too high on rare occasions.

## [3.2.0] - 2026-12-22

### Added
- **Copy diagnostics** reports how many translation requests were sent to each provider, how many texts
  they carried, and how long DLX cooldowns lasted in this session.

### Changed
- DLX translates neighbouring paragraphs together, up to 1,500 UTF-16 units and 50 texts per
  request. Texts and files with many short paragraphs finish in far fewer requests.
- When a grouped request fails, one dialog covers all its paragraphs. **Continue** sends them again
  in one request, and **Skip** keeps their original text.
- When DLX hands a group to the official DeepL API, the group is split to fit that service. A retry
  sends only the texts that are still untranslated.

### Fixed
- Editing a very long text no longer slows down on every keystroke. The chunk counter updates after
  a short pause.
- An empty answer for one text in a grouped DLX request no longer discards the other translations.

## [3.1.1] - 2026-12-22

### Changed
- AI is temporarily unavailable while its running cost is reduced. The **AI** switch stays visible
  with a **Coming soon** label, **Open in AI** is hidden, and the app sends no Cloud AI requests.
  Glossaries, registers, philological notes, term extraction, and the editorial check work only in
  AI mode, so they pause too. Your Cloud AI settings, token, glossaries, and history are kept.

### Fixed
- An empty answer from DLX now counts as a failure and is retried instead of appearing as a
  finished translation. Empty results saved by earlier versions are ignored.
- **Copy diagnostics** keeps the reasons for DLX startup, cooldown, Cloud AI, term extraction, file,
  glossary, history, and settings errors. Text, keys, tokens, and addresses remain redacted.
- An unexpected translation failure points to **Copy diagnostics** instead of advising to check DLX
  in every mode.

## [3.1.0] - 2026-11-29

### Added
- Enable **Editorial check** in AI mode to check a draft for demonstrable translation defects
  using additional quota. Segments without identified defects keep their original draft.
- Standard Cloud AI tokens can extract document terms with Hydrogen. Review the document brief,
  citation forms, parts of speech, and sense notes before applying them to the translation.

### Changed
- Cloud AI measures quotas in weighted units. Hydrogen uses one quota unit per metered UTF-16
  unit and Neon uses 2.5, rounded up per dispatch. New tokens default to 900,000 units per day
  and 1,800,000 per month.
- The main window starts in **DLX** mode. Choose **AI** to show Cloud AI controls for the
  current session. Settings keeps a separate backend preference for DLX mode and migrates
  existing profiles with their credentials, glossaries, and translation history intact.
- The selection shortcut always translates through DLX and shows its errors and cooldown.
  **Open in AI** moves the selected text to the main window with notes enabled. Translation
  starts when you choose **Translate**.
- Cloud AI adapts Gemini's thinking level to the translation register and notes setting. It uses
  more focused translation prompts and anchors philological notes to the translated phrase.
- Cloud AI applies glossary entries to regular English, German, and Ukrainian inflections and
  passes part-of-speech and sense hints to the translation model.

### Fixed
- PDF import reconnects sentences split across pages. AI translates supported Word paragraphs
  containing hyperlinks as a unit and preserves the links when saving the translation.
- AI translations reuse cached dialogue only in matching source context. Edited document briefs
  and Cloud prompt or model updates refresh cached translations. Partial Cloud cache hits keep
  surrounding paragraphs available to the model.

## [3.0.0] - 2026-11-28

### Added
- Choose **DLX only** in Settings to keep translations on the configured DLX provider.
- Added the self-hosted Cloud AI proxy for team translation and term extraction, with personal
  access tokens, usage quotas, and a shared Firestore cache.
- Connect the desktop app to a Cloud AI server in Settings. In Automatic mode, short neutral
  snippets start with DLX and can fall back to Cloud AI and the official DeepL API. Files, longer
  texts, and philological requests use Cloud AI when configured. Cloud AI only skips DLX startup.
- Manage saved glossaries locally and import or export them as UTF-8 CSV or TSV.
- Extract candidate terms from an open file or the editor with Cloud AI. Review, edit, and save
  the equivalents, then translate the same input with the approved terms.
- Choose a stylistic register, glossary, analysis tier, and context hint from the translation
  window. Inspect a segment's alternatives, idioms, grammar notes, and matched terminology.
  History restores notes alongside the saved translation.
- Open **Explain / Notes** after translating a selection to request Cloud AI explanations.
  If deep analysis is unavailable for the token, the popup requests standard notes.
- Attach philological notes as native Word comments when exporting DOCX or PDF translations
  to Word.

### Changed
- The official DeepL provider can translate adjacent uncached segments in a single request
  while preserving their order in the preview and exported file.
- Cloud AI settings have a dedicated section with a masked token, quota check, and hybrid
  threshold. The new controls and notes views are available in Ukrainian.
- Require `https://` for non-loopback Cloud AI and authenticated external DLX server URLs, and
  enforce bounded input file and archive sizes when opening documents or glossaries.
- Apply per-token Cloud AI request limits on each instance and minimum quota charges for Gemini
  requests.

### Fixed
- Added `/health` for public Cloud Run health checks. Existing container probes can use `/healthz`.
- Sanitize XML-incompatible control characters before writing Word translations, escape leading
  spreadsheet formula prefixes when exporting CSV or TSV glossaries, verify the bundled DLX
  executable SHA-256 before launch and pass its token through the environment. Enable SQLite
  `secure_delete` on local history, cache, and glossary stores.
- Skip shared Firestore cache writes for Cloud AI requests that combine notes with preceding context.

## [2.0.0] - 2026-11-28

### Added
- The Windows build can optionally start in the notification area when you sign in.
- Select text in another application and press Ctrl+C twice to translate it in a popup.
  Change or disable the selection hotkey in Settings.
- Minimize or close the window to keep translations running in the system tray. The tray icon
  shows provider status and the DLX cooldown. Launching again opens the existing window.
  Choose Exit from the tray or File menu to quit.
- Choose **Official DeepL API only** in Settings to use your DeepL API key for text and files.
  Automatic mode uses DLX with official API fallback when a key is available.
- Reuse completed paragraph and file-segment translations for up to 30 days. Settings can
  clear the translation cache or turn it off.
- Copied diagnostics show the translation worker limit, local cache hits and misses,
  shared results, request pacing, and retry waits alongside provider attempt timings.

### Changed
- See the time remaining before a translation retry in the status bar, and use Cancel to
  keep completed work and stop the retry.
- Reopening a TXT file reuses cached translations for unchanged paragraphs and preserves the
  original paragraph separators in the export.
- Translate with up to two DLX requests at a time while keeping the preview in input order.
  Set Concurrent DLX requests to 1 in Settings to translate sequentially.
- Show paragraph or file-segment progress while streaming completed chunks.
- Use up to 1500 UTF-16 units per DLX request by default. Saved chunk sizes still apply.
- With a chunk size of 750 UTF-16 units or less, send two adjacent chunks that need
  translation in one DLX request when possible.
- Retry temporary translation failures after about two seconds. Server-specified rate-limit
  waits still apply.

### Fixed
- Distinguish DLX authentication failures from ambiguous access denials and report rate limits
  without guessing their cause. After a DLX rate limit, open Settings from the status bar
  to add a DeepL API key for future jobs.
- Upgrade unversioned settings that still use the old 2.5-second request delay to the
  current zero-second default. A 2.5-second delay saved after the upgrade is kept.

### Known issues
- Long-file translation through the live bundled provider remains unverified. Long-file
  translation and export were exercised with a scripted loopback server.

## [1.0.0] - 2026-11-27

### Added
- Open Help → About DLX Tray to see the installed version and the DLX and Qt license notices.
- Copy a Markdown diagnostics report from About or the translation error dialog to share
  version, provider and recent request details without translation text or credentials.
- Follow the illustrated Windows install guide and FAQ for rate limits, SmartScreen and DeepL API keys.

### Changed
- Update bundled DLX for translation without an API key. A short English-to-Ukrainian
  translation passed through the installed Windows app.
- Start the next translation chunk immediately by default. Custom request delays and
  rate-limit waits still apply.

### Fixed
- Bundled DLX passes through the upstream retry delay after a rate limit.
- Bundled DLX keeps cached results for single-text and batch requests distinct and prevents
  queued requests from reaching the upstream service during cooldown.

### Known issues
- Long-file translation through the live bundled provider remains unverified. A short
  installed translation passed through bundled DLX, and long-file translation and UTF-8
  export passed through a scripted loopback server.

## [0.9.0] - 2026-11-19

### Changed
- Pause 2.5 seconds between translation chunks by default. Keep the DLX cooldown across jobs
  after a rate limit and avoid retrying before the server's requested time.

### Added
- Build a standalone Windows app folder with bundled DLX and Ukrainian translations using
  `scripts/build.ps1`.
- Show the DLX Tray icon in Windows and the app version in the executable properties.
- Install DLX Tray for the current Windows user without administrator rights. Setup adds a Start
  menu shortcut and offers a desktop shortcut. Uninstall offers to remove settings, history, and logs.
- Download `DLX-Tray-Setup-0.9.0.exe` from GitHub Releases.

### Fixed
- Build the bundled DLX with the updated DeepL endpoint for anonymous translation.
- Keep user data during an in-place upgrade and require DLX Tray to close before uninstalling.

### Known issues
- Long file translations through the live DLX endpoint remain unverified. File translation was
  tested with a scripted local server.

## [0.8.0] - 2026-11-19

### Added
- Choose English or Ukrainian for the interface in Settings. The choice applies on restart.

### Changed
- The source and target lists show language names in the interface language and follow its
  alphabetical order. The detected source language uses the same localized name.

### Fixed
- File pickers in Ukrainian mode show Ukrainian labels and standard buttons.
- Remove an outdated Settings message that said translation history would arrive in a future update.

### Known issues
- Bundled DLX v1.3.1 can return HTTP 429. Localization was verified with a local scripted server.
  Live file translation remains unverified. See
  [DLX issue #248](https://github.com/OwO-Network/DLX/issues/248).

## [0.7.0] - 2026-11-19

### Added
- Save completed text and file translations locally, search history case-insensitively, reopen
  translations in the editors, and delete individual entries or clear the history.
- Turn off history recording or set how many recent translations to keep in Settings.
- Canceled translations are excluded from history.

### Known issues
- Bundled DLX v1.3.1 can return HTTP 429. History was verified with a local scripted server.
  Live file translation remains unverified. See
  [DLX issue #248](https://github.com/OwO-Network/DLX/issues/248).

## [0.6.0] - 2026-11-19

### Added
- Open or drop TXT, DOCX and PDF files, follow translation progress, and save the result.
- Open plain text with encodings such as Windows-1251 and UTF-16 and save as UTF-8.
- Keep text editor contents while translating a file and confirm before discarding a file translation.
- DOCX translation preserves paragraph styles, headings, lists, tables, headers and footers.
- PDF translation reconstructs paragraphs from the text layer and exports to DOCX or UTF-8 TXT.

### Known issues
- File translation was verified with a local scripted server. Live file translation remains
  unverified. Bundled DLX v1.3.1 can return HTTP 429. See
  [DLX issue #248](https://github.com/OwO-Network/DLX/issues/248).

## [0.5.0] - 2026-11-18

### Added
- A Settings dialog for chunk size, request delay, retries, and official DeepL formality.
- Save, remove, or test a masked DeepL API key from Settings. Changes apply to the next translation.
- Choose Light, Dark, or Follow Windows in Settings. Themes change without restarting.
- Save preferences for the upcoming interface language and translation history features.
- Restore the main window's size, position, maximized state, and last selected languages at startup.

### Fixed
- Keep unrelated changes from other running instances when saving preferences.

### Known issues
- Bundled DLX v1.3.1 can return HTTP 429 even on a short request. Live translation through the
  bundled server was deferred for this release. The official DeepL API was verified with a
  configured key. See [DLX issue #248](https://github.com/OwO-Network/DLX/issues/248).

## [0.4.0] - 2026-11-18

### Added
- With `DLX_DEEPL_API_KEY` configured, use the official DeepL API for a chunk when DLX is
  rate-limited or unavailable. Translation can also start when bundled DLX fails to launch.
- After DLX returns HTTP 429, use the configured official API during a cooldown that carries
  over to the next translation job.
- Read the official DeepL API key from Windows Credential Manager at startup when the effective
  `DLX_DEEPL_API_KEY` override from the process environment or development `.env` is missing or blank.
- If a chunk cannot be translated after retries, pause so you can retry it, keep its original
  text and move on, or cancel and keep the result so far.
- The status bar shows which provider is handling translation and warns when DLX reaches its
  rate limit, including the retry delay when the app is waiting to retry DLX.

### Known issues
- Bundled DLX v1.3.1 can return HTTP 429 even on a short request. The cause is unconfirmed.
  See [DLX issue #248](https://github.com/OwO-Network/DLX/issues/248) for upstream reports.
  Translation through the official DeepL API was verified with a configured key.

## [0.3.0] - 2026-11-18

### Added
- Translator layout with side-by-side editors, language pickers and swap, a character and chunk
  counter, a Translate control with Ctrl+Enter, and result copying.
- Translate in the background with chunk progress and results that appear as chunks finish.
  Cancel to stop after the current request and keep completed chunks.
- Auto-detect shows the detected source language after translation and uses it to swap languages
  and texts.
- Start bundled DLX in the background, show its startup status, and stop it when Tray exits.
  A configured external DLX server takes precedence.

### Fixed
- Preserve path prefixes and query parameters in configured DLX server URLs.

### Known issues
- The bundled DLX server can receive HTTP 429 from DeepL. If retries are exhausted, translation
  stops and keeps any completed chunks. Live translation through bundled DLX remains unverified.

## [0.2.0] - 2026-11-18

### Added
- Load preferences from `%APPDATA%\DLX Tray\settings.json` with `DLX_*` development overrides,
  and keep a rotating startup and diagnostics log in `%APPDATA%\DLX Tray\logs`.
- Language, formality, chunk and translation result models with a translation error hierarchy.
- Text chunker that splits any text into pieces of at most 1500 UTF-16 units (1400 by default),
  cutting at paragraph, line, sentence and word boundaries and restoring the layout exactly.
- DLX HTTP client and local process manager with authenticated requests, startup health checks,
  and automatic cleanup on Windows.
- Cancellable translation jobs with progress, partial results, and retry backoff that respects
  `Retry-After` when DLX rate-limits requests.
- Weekly CI watch for new DLX releases, with an issue linking the release notes and asset checksum.
- Property-based tests (hypothesis) and realistic test texts in `tests/fixtures/`.
- 85% coverage gate for `core`, `providers`, `services`, and `fileio`, plus a runtime dependency
  license check and Dependabot.

### Changed
- Depend on `pyside6-essentials` instead of the full `pyside6`: Qt takes ~210 MB instead of
  ~650 MB, which keeps the future installer much smaller.

## [0.1.0] - 2026-11-17

### Added
- Project skeleton: PySide6 app with an empty main window, uv project, ruff, pyright, pytest,
  pre-commit hooks and CI on Windows.
- Script to download the pinned DLX v1.3.1 binary with SHA-256 verification.

[Unreleased]: https://github.com/zrumyk/DLX-Tray/compare/v4.11.0...HEAD
[4.11.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.10.2...v4.11.0
[4.10.2]: https://github.com/zrumyk/DLX-Tray/compare/v4.10.1...v4.10.2
[4.10.1]: https://github.com/zrumyk/DLX-Tray/compare/v4.10.0...v4.10.1
[4.10.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.9.1...v4.10.0
[4.9.1]: https://github.com/zrumyk/DLX-Tray/compare/v4.9.0...v4.9.1
[4.9.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.8.0...v4.9.0
[4.8.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.7.0...v4.8.0
[4.7.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.6.0...v4.7.0
[4.6.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.5.0...v4.6.0
[4.5.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.4.0...v4.5.0
[4.4.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.3.0...v4.4.0
[4.3.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.2.0...v4.3.0
[4.2.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.1.0...v4.2.0
[4.1.0]: https://github.com/zrumyk/DLX-Tray/compare/v4.0.0...v4.1.0
[4.0.0]: https://github.com/zrumyk/DLX-Tray/compare/v3.2.0...v4.0.0
[3.2.0]: https://github.com/zrumyk/DLX-Tray/compare/v3.1.1...v3.2.0
[3.1.1]: https://github.com/zrumyk/DLX-Tray/compare/v3.1.0...v3.1.1
[3.1.0]: https://github.com/zrumyk/DLX-Tray/compare/v3.0.0...v3.1.0
[3.0.0]: https://github.com/zrumyk/DLX-Tray/compare/v2.0.0...v3.0.0
[2.0.0]: https://github.com/zrumyk/DLX-Tray/compare/v1.0.0...v2.0.0
[1.0.0]: https://github.com/zrumyk/DLX-Tray/compare/v0.9.0...v1.0.0
[0.9.0]: https://github.com/zrumyk/DLX-Tray/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/zrumyk/DLX-Tray/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/zrumyk/DLX-Tray/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/zrumyk/DLX-Tray/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/zrumyk/DLX-Tray/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/zrumyk/DLX-Tray/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/zrumyk/DLX-Tray/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/zrumyk/DLX-Tray/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/zrumyk/DLX-Tray/releases/tag/v0.1.0
