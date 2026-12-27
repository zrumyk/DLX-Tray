pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Item {
    id: page

    required property var shell
    readonly property var settings: shell.settings_page
    readonly property var values: settings.values
    readonly property var overrides: settings.overrides
    readonly property bool narrow: width < 700
    readonly property list<Item> sections: [general, service, requests, storage, backup, gemini]
    // The last section that starts above the first third of the view.
    readonly property int currentSection: {
        if (view.contentY > 0 && view.atYEnd)
            return sections.length - 1;
        const limit = view.contentY + view.height / 3;
        return sections.reduce((found, section, index) => section.y <= limit ? index : found, 0);
    }

    // The value of `name` cannot be edited while an environment variable sets it.
    function editable(name: string): bool {
        return overrides[name] === undefined;
    }
    function unreadable(field: string): string {
        return settings.unreadable_keys.includes(field) ? qsTr("Could not be read") : "";
    }
    function reveal(item: Item): void {
        const top = item.mapToItem(sheet, 0, 0).y;
        const margin = Theme.gapHuge;
        if (top - margin < view.contentY)
            view.contentY = Math.max(0, top - margin);
        else if (top + item.height + margin > view.contentY + view.height)
            view.contentY = Math.min(Math.max(0, view.contentHeight - view.height), top + item.height + margin - view.height);
    }
    function announce(note: Item): void {
        const text = (note as ThemedText).text;
        if (text && visible)
            note.Accessible.announce(text);
    }
    // The result of a restore stands there.
    function revealBackup(): void {
        if (visible && shell.backup_controller.take_reveal())
            revealing.start();
        if (revealing.running)
            view.contentY = Math.min(backup.y, Math.max(0, view.contentHeight - view.height));
    }
    function isInside(item: Item): bool {
        for (let parent = item; parent; parent = parent.parent)
            if (parent === sheet)
                return true;
        return false;
    }

    onVisibleChanged: revealBackup()
    Component.onCompleted: revealBackup()

    // The sections of a new page find their places with its first pictures, which can take a while.
    Timer {
        id: revealing
        interval: 2000
    }
    Connections {
        target: view
        enabled: revealing.running
        function onContentHeightChanged(): void {
            page.revealBackup();
        }
        function onHeightChanged(): void {
            page.revealBackup();
        }
        function onMovementStarted(): void {
            revealing.stop();
        }
    }

    Connections {
        target: page.settings
        function onField_requested(name: string): void {
            const fields = {
                api_key: key,
                gemini_free_key: freeKey,
                gemini_paid_key: paidKey,
                gemini_daily_limit: dailyLimit,
                gemini_monthly_limit: monthlyLimit,
                selection_hotkey: hotkey,
                capture_hotkey: captureHotkey
            };
            fields[name].forceActiveFocus(Qt.TabFocusReason);
        }
    }
    Connections {
        target: page.Window.window
        function onActiveFocusItemChanged(): void {
            const item = page.Window.activeFocusItem;
            if (page.visible && item && page.isInside(item))
                page.reveal(item);
        }
    }

    ColumnLayout {
        id: contents
        visible: !page.narrow
        width: 190
        spacing: 2
        Accessible.role: Accessible.PageTabList
        Accessible.name: qsTr("Sections")

        Repeater {
            model: page.sections.length

            ActionButton {
                required property int index

                objectName: "section_" + index
                Layout.fillWidth: true
                quiet: true
                current: index === page.currentSection
                Accessible.role: Accessible.PageTab
                Accessible.selected: current
                text: (page.sections[index] as SettingsSection).title
                onClicked: view.contentY = Math.min(page.sections[index].y, Math.max(0, view.contentHeight - view.height))
            }
        }
    }
    Flickable {
        id: view
        objectName: "settings_view"
        anchors.left: page.narrow ? parent.left : contents.right
        anchors.leftMargin: page.narrow ? 0 : Theme.gapLarge
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: bar.top
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        contentHeight: sheet.height
        ScrollBar.vertical: ScrollBar {
            Accessible.name: qsTr("Settings")
        }

        ColumnLayout {
            id: sheet
            width: Math.min(view.width - Theme.gapLarge, 680)
            spacing: Theme.gapMedium

            SettingsSection {
                id: general
                name: qsTr("General")

                Line {
                    label: qsTr("Theme")
                    note: page.overrides.theme ?? ""

                    ButtonGroup {
                        id: themes
                    }
                    ThemeOption {
                        id: systemTheme
                        code: "system"
                        text: qsTr("Follow Windows")
                        sample: Theme.sampleLight
                        secondSample: Theme.sampleDark
                    }
                    ThemeOption {
                        id: lightTheme
                        code: "light"
                        text: qsTr("Light")
                        sample: Theme.sampleLight
                    }
                    ThemeOption {
                        id: darkTheme
                        code: "dark"
                        text: qsTr("Dark")
                        sample: Theme.sampleDark
                    }
                }
                Line {
                    label: qsTr("Interface language")
                    note: page.overrides.ui_language ?? qsTr("Restart DLX Tray to apply the interface language.")

                    Choice {
                        field: "ui_language"
                        label: qsTr("Interface language")
                        model: [
                            {
                                code: "en",
                                name: qsTr("English")
                            },
                            {
                                code: "uk",
                                name: qsTr("Ukrainian")
                            }
                        ]
                    }
                }
                Line {
                    label: qsTr("Selection hotkey")
                    note: page.overrides.selection_hotkey ?? qsTr("Use Ctrl+C,C (copy twice), Ctrl+Shift plus a letter, or leave blank to disable.")

                    Field {
                        id: hotkey
                        field: "selection_hotkey"
                        label: qsTr("Selection hotkey")
                    }
                }
                Line {
                    label: qsTr("Screen capture hotkey")
                    note: page.overrides.capture_hotkey ?? qsTr("Use Ctrl+Shift plus a letter, or leave blank to disable.")

                    Field {
                        id: captureHotkey
                        field: "capture_hotkey"
                        label: qsTr("Screen capture hotkey")
                    }
                }
                Line {
                    label: qsTr("Ignore shortcuts in these apps")
                    note: page.overrides.ignored_apps ?? qsTr("Both shortcuts do nothing in these apps, and the keys go to the app. Only the file name is stored, never a window title.")

                    IgnoredApps {
                        Layout.fillWidth: true
                        shell: page.shell
                        enabled: page.editable("ignored_apps")
                    }
                }
                Check {
                    field: "autostart"
                    visible: page.settings.has_autostart
                    enabled: page.settings.can_edit_autostart
                    text: qsTr("Start DLX Tray when I sign in to Windows")
                }
                Note {
                    visible: page.settings.has_autostart && !page.settings.can_edit_autostart
                    text: qsTr("Could not read Windows startup settings.")
                }
                Check {
                    field: "check_updates"
                    text: qsTr("Check for updates once a day")
                    Accessible.description: updateNote.text
                }
                Note {
                    id: updateNote
                    text: page.overrides.check_updates ?? qsTr("DLX Tray asks GitHub for the number of the latest release. Your texts, settings and identifiers are not sent, but GitHub sees your IP address. An update is downloaded only after you press Update.")
                }
            }
            SettingsSection {
                id: service
                name: qsTr("Translation service")

                Line {
                    label: qsTr("DLX mode backend")
                    note: page.overrides.dlx_mode ?? ""

                    Choice {
                        field: "dlx_mode"
                        label: qsTr("DLX mode backend")
                        model: [
                            {
                                code: "dlx_with_deepl_fallback",
                                name: qsTr("DLX with DeepL API fallback")
                            },
                            {
                                code: "official_only",
                                name: qsTr("Official DeepL API only")
                            },
                            {
                                code: "dlx_only",
                                name: qsTr("DLX only")
                            }
                        ]
                    }
                }
                Line {
                    label: qsTr("DeepL API key")
                    note: page.settings.key_overridden ? "" : qsTr("Clear the field and save to remove the stored key.")

                    Field {
                        id: key
                        field: "api_key"
                        enabled: !page.settings.is_busy
                        readOnly: page.settings.key_overridden
                        echoMode: TextInput.Password
                        maximumLength: 32767
                        placeholderText: readOnly ? qsTr("Provided by DLX_DEEPL_API_KEY") : page.unreadable(field)
                        label: qsTr("DeepL API key")
                    }
                    ActionButton {
                        objectName: "check_key"
                        enabled: page.settings.can_check_key
                        text: qsTr("Test key")
                        onClicked: page.settings.check_key()
                    }
                }
                Line {
                    visible: keyMessage.text

                    Outcome {
                        id: keyMessage
                        objectName: "key_message"
                        text: page.settings.key_message
                    }
                }
                Line {
                    label: qsTr("Formality")
                    note: page.overrides.formality ?? qsTr("Formality applies to the official DeepL API only.")

                    Choice {
                        field: "formality"
                        enabled: page.settings.can_edit_formality
                        label: qsTr("Formality")
                        model: [
                            {
                                code: "default",
                                name: qsTr("Default")
                            },
                            {
                                code: "more",
                                name: qsTr("More formal")
                            },
                            {
                                code: "less",
                                name: qsTr("Less formal")
                            },
                            {
                                code: "prefer_more",
                                name: qsTr("Prefer more formal")
                            },
                            {
                                code: "prefer_less",
                                name: qsTr("Prefer less formal")
                            }
                        ]
                        onChosen: code => page.settings.choose_formality(code)
                    }
                }
            }
            SettingsSection {
                id: requests
                name: qsTr("DLX requests")

                Line {
                    label: qsTr("Chunk size (UTF-16 units)")
                    note: page.overrides.chunk_size ?? ""

                    Count {
                        field: "chunk_size"
                        label: qsTr("Chunk size (UTF-16 units)")
                        from: 200
                        to: 1500
                        stepSize: 100
                    }
                }
                Line {
                    label: qsTr("Delay between requests (s)")
                    note: page.overrides.request_delay ?? ""

                    Count {
                        field: "request_delay"
                        label: qsTr("Delay between requests (s)")
                        decimals: 3
                        to: 10
                        stepSize: 0.5
                    }
                }
                Line {
                    label: qsTr("Concurrent DLX requests")
                    note: page.overrides.dlx_concurrency ?? ""

                    Count {
                        field: "dlx_concurrency"
                        label: qsTr("Concurrent DLX requests")
                        from: 1
                        to: 2
                    }
                }
                Line {
                    label: qsTr("Retries after the first attempt")
                    note: page.overrides.retries ?? ""

                    Count {
                        field: "retries"
                        label: qsTr("Retries after the first attempt")
                    }
                }
            }
            SettingsSection {
                id: storage
                name: qsTr("History and cache")

                Check {
                    field: "history_enabled"
                    text: qsTr("Enable translation history")
                }
                Line {
                    label: qsTr("History entry limit")
                    note: page.overrides.history_limit ?? page.overrides.history_enabled ?? ""

                    Count {
                        field: "history_limit"
                        enabled: page.settings.can_edit_history_limit
                        label: qsTr("History entry limit")
                        from: 1
                        stepSize: 10
                    }
                }
                Check {
                    field: "cache_enabled"
                    text: qsTr("Enable translation cache")
                }
                Note {
                    text: page.overrides.cache_enabled ?? ""
                }
                ActionButton {
                    objectName: "clear_cache"
                    enabled: page.settings.can_clear_cache
                    text: qsTr("Clear translation cache")
                    onClicked: page.settings.ask_to_clear_cache()
                }
            }
            BackupSection {
                id: backup
                shell: page.shell
                onYChanged: page.revealBackup()
                // A new message can stand below the edge of a small window.
                onHeightChanged: if (page.visible && !revealing.running && shell.backup_controller.note)
                    page.reveal(this)
            }
            SettingsSection {
                id: gemini
                name: qsTr("Gemini AI")
                title: page.shell.ai_tools.offered ? name : qsTr("Gemini AI · Coming soon")
                // Saving keeps the keys shown in the disabled fields.
                enabled: page.shell.ai_tools.offered

                Note {
                    text: page.shell.ai_tools.offered ? qsTr("The app asks Google directly with your own keys. One key is enough. With both, the free one goes first, and the paid one takes over when the free one is used up, overloaded or slow.") : qsTr("AI translation is off for now. The keys that are saved here stay.")
                }
                Line {
                    label: qsTr("Free Gemini key")
                    note: qsTr("From a Google project without billing. Google may use your texts to improve its products, and people may read them, so do not translate anything personal or confidential with this key. In the EEA, Switzerland and the United Kingdom, use only a paid key. If the project has billing, Google charges this key too, and the app does not notice.")

                    SecretField {
                        id: freeKey
                        plan: "free"
                        label: qsTr("Free Gemini key")
                    }
                }
                Line {
                    label: qsTr("Paid Gemini key")
                    note: qsTr("From another Google project with billing. You pay Google for these translations, and Google does not use your texts to improve its products.")

                    SecretField {
                        id: paidKey
                        plan: "paid"
                        label: qsTr("Paid Gemini key")
                    }
                }
                Line {
                    label: qsTr("Both keys")

                    ActionButton {
                        objectName: "check_gemini"
                        enabled: page.settings.can_check_gemini
                        text: qsTr("Check the keys")
                        onClicked: page.settings.check_gemini()
                    }
                }
                Line {
                    label: qsTr("No key yet?")

                    ActionButton {
                        objectName: "get_gemini_key"
                        text: qsTr("Get a key from Google")
                        onClicked: Qt.openUrlExternally("https://aistudio.google.com/api-keys")
                    }
                }
                Line {
                    visible: geminiMessage.text

                    Outcome {
                        id: geminiMessage
                        objectName: "gemini_message"
                        text: page.settings.gemini_message
                    }
                }
                Line {
                    label: qsTr("Spend limit for a day ($)")
                    note: page.overrides.gemini_daily_limit ?? ""

                    Count {
                        id: dailyLimit
                        field: "gemini_daily_limit"
                        label: qsTr("Spend limit for a day ($)")
                        decimals: 2
                        to: 1000
                    }
                }
                Line {
                    label: qsTr("Spend limit for a month ($)")
                    note: page.overrides.gemini_monthly_limit ?? qsTr("The app counts with the prices of 26 December 2026. A limit in the Google project protects you as well.")

                    Count {
                        id: monthlyLimit
                        field: "gemini_monthly_limit"
                        label: qsTr("Spend limit for a month ($)")
                        decimals: 2
                        to: 1000
                    }
                }
                Line {
                    label: qsTr("Wait for the free key, text (s)")
                    note: page.overrides.gemini_text_pause ?? ""

                    Count {
                        field: "gemini_text_pause"
                        label: qsTr("Wait for the free key, text (s)")
                        to: 60
                        stepSize: 5
                    }
                }
                Line {
                    label: qsTr("Wait for the free key, file (s)")
                    note: page.overrides.gemini_file_pause ?? qsTr("If the free key is free again within this time, the app waits. Otherwise it uses the paid key.")

                    Count {
                        field: "gemini_file_pause"
                        label: qsTr("Wait for the free key, file (s)")
                        to: 60
                        stepSize: 5
                    }
                }
                Check {
                    field: "gemini_flex_files"
                    text: qsTr("Files: half the price, but slower (paid key)")
                }
                Note {
                    text: page.overrides.gemini_flex_files ?? qsTr("An answer can take 1 to 15 minutes, and Google can refuse it when it is busy.")
                }
                Note {
                    objectName: "gemini_usage"
                    text: page.settings.gemini_usage
                }
            }
        }
    }
    Item {
        id: bar
        anchors.bottom: parent.bottom
        width: parent.width
        height: Theme.controlHeight + Theme.gapMedium

        RowLayout {
            // Under the sections that they save.
            x: view.x
            anchors.bottom: parent.bottom
            width: sheet.width
            spacing: Theme.gap

            Outcome {
                objectName: "settings_message"
                Layout.leftMargin: Theme.gapSmall
                horizontalAlignment: Text.AlignRight
                visible: true
                text: page.settings.message || (page.settings.dirty ? qsTr("There are unsaved changes") : "")
            }
            ActionButton {
                objectName: "settings_discard"
                enabled: page.settings.dirty && !page.settings.is_busy
                text: qsTr("Cancel")
                onClicked: page.settings.discard()
            }
            ActionButton {
                objectName: "settings_save"
                primary: true
                enabled: page.settings.can_save
                text: qsTr("Save")
                onClicked: page.settings.save()
            }
        }
    }

    component Line: SettingRow {
        // The theme samples need this width beside their label.
        narrow: sheet.width < 672
    }
    component Note: ThemedText {
        Layout.fillWidth: true
        visible: text
        color: Theme.muted
        font.pixelSize: Theme.noteText
        wrapMode: Text.Wrap
        Accessible.role: Accessible.StaticText
        Accessible.name: text
    }
    component Outcome: Note {
        Accessible.role: Accessible.AlertMessage
        onTextChanged: page.announce(this)
    }
    component SecretField: Field {
        required property string plan
        field: "gemini_" + plan + "_key"
        enabled: !page.settings.is_busy
        readOnly: page.settings.gemini_overridden.includes(plan)
        echoMode: TextInput.Password
        placeholderText: readOnly ? qsTr("Provided by %1").arg("DLX_GEMINI_" + plan.toUpperCase() + "_KEY") : page.unreadable(field)
    }
    component Field: InputField {
        required property string field
        required property string label

        objectName: field
        Layout.fillWidth: true
        enabled: page.editable(field)
        text: page.values[field]
        onTextEdited: page.settings.edit(field, text)
        onAccepted: page.settings.save()
        // Qt hides the name of a password field from screen readers, but not its description.
        Accessible.name: label
        Accessible.description: echoMode === TextInput.Password ? label : ""
    }
    component Choice: OptionPicker {
        required property string field

        objectName: field
        Layout.fillWidth: true
        enabled: page.editable(field)
        code: page.values[field]
        onChosen: code => page.settings.edit(field, code)
    }
    component Count: NumberField {
        required property string field

        objectName: field
        enabled: page.editable(field)
        value: Number(page.values[field])
        onEdited: value => page.settings.edit(field, value)
        onAccepted: page.settings.save()
    }
    component Check: ThemedCheck {
        required property string field

        objectName: field
        Layout.fillWidth: true
        enabled: page.editable(field)
        checked: page.values[field]
        onToggled: page.settings.edit(field, checked)
    }
    component ThemeOption: ThemeChoice {
        required property string code

        objectName: "theme_" + code
        ButtonGroup.group: themes
        enabled: page.editable("theme")
        checked: page.values.theme === code
        onToggled: page.settings.edit("theme", code)
        Keys.onLeftPressed: chooseNext(-1)
        Keys.onUpPressed: chooseNext(-1)
        Keys.onRightPressed: chooseNext(1)
        Keys.onDownPressed: chooseNext(1)

        function chooseNext(step: int): void {
            const options = [systemTheme, lightTheme, darkTheme];
            const next = options[(options.indexOf(this) + step + options.length) % options.length];
            next.forceActiveFocus(Qt.TabFocusReason);
            page.settings.edit("theme", next.code);
        }
    }
}
