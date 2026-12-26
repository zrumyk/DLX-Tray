pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtQuick.Layouts

// Several files, one row for each. They are translated one after the other.
Rectangle {
    id: sheet

    required property var shell
    readonly property var queue: shell.file_controller.file_queue
    readonly property var translation: shell.translation_controller
    readonly property bool busy: shell.operations_controller.is_busy
    readonly property bool running: queue.running
    // Whether this page translates with AI.
    readonly property bool ai: shell.ai_tools.ai_pages.includes("files")
    readonly property bool narrow: width < 720
    readonly property real neededHeight: Theme.sheetHead + 200 + foot.implicitHeight

    // The buttons wait until the first files are open.
    property bool opens: true

    // The file whose notes stand beside the list.
    property int notesOf: 0

    signal addRequested
    signal notesRequested(key: int)
    signal glossariesRequested

    // The button for the next step.
    function takeFocus(): void {
        const first = [cancel, start, save].find(button => button.visible && button.enabled) ?? add;
        first.forceActiveFocus(Qt.OtherFocusReason);
    }
    // The keys follow the work, unless the user is at a row or somewhere else.
    function followWork(): void {
        const held = Window.activeFocusItem;
        if (visible && (opens || !held || !held.visible || [add, cancel, save, start].includes(held)))
            focusing.restart();
        opens = false;
    }
    function saveAll(): void {
        folderDialog.currentFolder = shell.originals_folder(false);
        folderDialog.open();
    }
    function saveRow(key: int): void {
        rowDialog.key = key;
        rowDialog.nameFilters = shell.listed_filters(key);
        rowDialog.selectedFile = shell.listed_url(key);
        rowDialog.selectedNameFilter.index = 0;
        rowDialog.open();
    }

    onRunningChanged: followWork()
    onBusyChanged: settled.restart()

    // Both go away together with the list, which a delayed function would not.
    Timer {
        id: settled
        interval: 0
        // Between two files it is free for a moment.
        onTriggered: if (!sheet.busy && !sheet.running)
            sheet.followWork()
    }
    Timer {
        id: focusing
        interval: 0
        onTriggered: sheet.takeFocus()
    }

    radius: Theme.panelRadius
    color: queue.finished ? Theme.result : Theme.surface
    border.width: (ai || queue.finished) && !Theme.contrast ? 0 : 1
    border.color: Theme.line

    AiTint {
        shown: sheet.ai
    }
    AiHem {
        shown: sheet.ai && !sheet.running
        paid: sheet.queue.cost !== ""
    }
    FolderDialog {
        id: folderDialog
        objectName: "list_folder_dialog"
        title: qsTr("Save all translations")
        onVisibleChanged: sheet.shell.set_file_dialog_open(visible)
        onAccepted: sheet.shell.save_all_files(selectedFolder)
        onRejected: sheet.shell.save_rejected()
    }
    FileDialog {
        id: rowDialog
        objectName: "list_save_dialog"

        property int key

        fileMode: FileDialog.SaveFile
        title: qsTr("Save translation")
        onVisibleChanged: sheet.shell.set_file_dialog_open(visible)
        onAccepted: sheet.shell.save_listed(key, selectedFile, selectedNameFilter.index)
    }
    LanguageHeading {
        id: source
        objectName: "source_languages"
        x: Theme.gap
        y: 8
        most: (parent.width - glossaryButton.width - swap.width - 5 * Theme.gap - 14) / 2
        label: qsTr("Source language")
        model: sheet.shell.source_languages
        code: sheet.translation.source_code
        enabled: sheet.translation.can_choose_languages && !sheet.queue.running
        onChosen: code => sheet.translation.choose_source(code)
    }
    SwapButton {
        id: swap
        objectName: "swap"
        x: source.x + source.width + Theme.gap
        y: 8
        enabled: false
        hint: qsTr("Only the languages of a text can be swapped.")
    }
    LanguageHeading {
        objectName: "target_languages"
        x: swap.x + swap.width + Theme.gapSmall
        y: 8
        most: source.most
        label: qsTr("Target language")
        model: sheet.shell.target_languages
        code: sheet.translation.target_code
        enabled: sheet.translation.can_choose_languages && !sheet.queue.running
        onChosen: code => sheet.translation.choose_target(code)
    }
    GlossaryButton {
        id: glossaryButton
        objectName: "glossary_button"
        anchors.right: parent.right
        anchors.rightMargin: 14
        y: 10
        glossaries: sheet.shell.glossary_panel
        collapsed: sheet.narrow
        onClicked: glossaryPanel.visible ? glossaryPanel.close() : glossaryPanel.open()

        GlossaryPanel {
            id: glossaryPanel
            objectName: "glossary_panel"
            x: glossaryButton.width - width
            y: glossaryButton.height + 6
            glossaries: sheet.shell.glossary_panel
            onAllRequested: sheet.glossariesRequested()
        }
    }

    ListView {
        id: rows
        objectName: "file_rows"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: foot.top
        anchors.margins: 14
        anchors.topMargin: Theme.sheetHead
        anchors.bottomMargin: Theme.gap
        clip: true
        spacing: Theme.gap
        boundsBehavior: Flickable.StopAtBounds
        // Tab goes through the buttons of the rows, so all of them have to exist. There are few.
        keyNavigationEnabled: false
        cacheBuffer: 100 * count
        model: sheet.queue.rows
        Accessible.role: Accessible.List
        Accessible.name: qsTr("Files")
        ScrollBar.vertical: ScrollBar {
            Accessible.name: qsTr("Files")
        }

        delegate: Rectangle {
            id: row

            required property int index
            required property bool kept
            required property int key
            required property string kind
            required property string name
            required property string details
            required property string state_name
            required property string words
            required property real share
            required property bool outdated
            required property int notes
            readonly property bool works: ["images", "working", "paused", "stopping"].includes(state_name)
            readonly property bool warns: ["bad", "wordless", "failed", "paused"].includes(state_name)
            readonly property bool translated: state_name === "done" || state_name === "saved"

            width: ListView.view.width
            // The waves of a file that AI translates stand below its words.
            readonly property bool waves: works && sheet.ai && !Theme.contrast

            height: Math.max(54, texts.implicitHeight + 14) + (waves ? 8 : 0)
            radius: 10
            color: works ? (sheet.ai ? Theme.aiSoft : Theme.accentSoft) : sheet.ai || sheet.queue.finished ? Theme.surface : Theme.sunken
            border.width: Theme.contrast ? 1 : 0
            border.color: Theme.line
            Accessible.role: Accessible.ListItem
            Accessible.name: `${name}, ${words}`
            // The button with the focus of the keys has to be seen. A click must not move it away.
            function reveal(focused: bool): void {
                if (focused)
                    rows.positionViewAtIndex(index, ListView.Contain);
            }

            // The file that is translated stays in sight.
            onWorksChanged: if (works) rows.positionViewAtIndex(index, ListView.Contain)

            // Only a row that works has them, because a list can be long.
            Loader {
                active: row.waves
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                anchors.leftMargin: 8
                anchors.rightMargin: 8
                height: 11

                sourceComponent: AiWaves {
                    objectName: "row_waves"
                    moving: row.state_name === "working"
                    paid: sheet.shell.ai_work.paid
                }
            }
            KindBadge {
                x: 10
                anchors.verticalCenter: parent.verticalCenter
                kind: row.kind
            }
            Column {
                id: texts
                x: 62
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - x - actions.width - 14
                spacing: row.works ? 2 : 0

                ElidedText {
                    objectName: "row_name"
                    width: parent.width
                    text: row.name
                    elide: Text.ElideMiddle
                    font.weight: Font.DemiBold
                    Accessible.ignored: true
                }
                ThemedText {
                    objectName: "row_words"
                    width: parent.width
                    text: row.warns || sheet.narrow ? row.words : `${row.details}  ·  ${row.words}`
                    color: row.warns ? Theme.warn : Theme.muted
                    font.pixelSize: Theme.noteText
                    wrapMode: Text.Wrap
                    Accessible.ignored: true
                }
                Rectangle {
                    visible: row.works && !row.waves
                    width: parent.width
                    height: 4
                    radius: 2
                    color: Theme.surface

                    Rectangle {
                        width: parent.width * row.share
                        height: parent.height
                        radius: 2
                        color: row.state_name === "paused" ? Theme.warn : sheet.ai ? Theme.ai : Theme.accent
                    }
                }
            }
            Row {
                id: actions
                anchors.right: parent.right
                anchors.rightMargin: 6
                anchors.verticalCenter: parent.verticalCenter

                Icon {
                    visible: row.translated
                    width: 26
                    height: Theme.controlHeight
                    size: 14
                    text: "\uE73E"
                    color: sheet.ai ? Theme.ai : Theme.accent
                }
                ActionButton {
                    objectName: "row_kept"
                    visible: row.translated && row.kept
                    quiet: true
                    glyph: "\uE946"
                    glyphColor: Theme.muted
                    hint: qsTr("What stays as it is in %1").arg(row.name)
                    onClicked: sheet.shell.show_listed_left(row.key)
                    onVisualFocusChanged: row.reveal(visualFocus)
                }
                ActionButton {
                    objectName: "row_notes"
                    visible: row.translated && row.notes > 0
                    quiet: true
                    current: sheet.notesOf === row.key
                    glyph: "\uE70B"
                    glyphColor: Theme.ai
                    text: sheet.narrow ? row.notes : qsTr("Notes: %1").arg(row.notes)
                    hint: qsTr("Notes for %1").arg(row.name)
                    onClicked: sheet.notesRequested(row.key)
                    onVisualFocusChanged: row.reveal(visualFocus)
                }
                ActionButton {
                    objectName: "row_again"
                    visible: row.state_name === "failed" || row.state_name === "cancelled" || row.outdated
                    quiet: true
                    glyph: "\uE72C"
                    text: sheet.narrow || row.outdated ? "" : qsTr("Try again")
                    hint: qsTr("Translate %1 again").arg(row.name)
                    enabled: sheet.queue.running || sheet.translation.can_start
                    onClicked: sheet.shell.translate_again(row.key)
                    onVisualFocusChanged: row.reveal(visualFocus)
                }
                ActionButton {
                    objectName: "row_save"
                    visible: row.state_name === "done"
                    quiet: true
                    enabled: sheet.queue.can_save
                    glyph: "\uE74E"
                    hint: qsTr("Save %1…").arg(row.name)
                    onClicked: sheet.saveRow(row.key)
                    onVisualFocusChanged: row.reveal(visualFocus)
                }
                ActionButton {
                    objectName: "row_show"
                    visible: row.state_name === "saved"
                    quiet: true
                    glyph: "\uE838"
                    hint: qsTr("Show %1 in its folder").arg(row.name)
                    onClicked: sheet.queue.show_in_folder(row.key)
                    onVisualFocusChanged: row.reveal(visualFocus)
                }
                ActionButton {
                    objectName: "row_remove"
                    quiet: true
                    enabled: row.state_name !== "opening" && row.state_name !== "stopping"
                    glyph: "\uE711"
                    glyphColor: Theme.muted
                    hint: row.works ? qsTr("Cancel %1").arg(row.name) : qsTr("Remove %1 from the list").arg(row.name)
                    onClicked: sheet.queue.remove(row.key)
                    onVisualFocusChanged: row.reveal(visualFocus)
                }
            }
        }
    }
    ColumnLayout {
        id: foot
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.margins: 14
        spacing: Theme.gap

        PageNote {
            objectName: "list_copy_failed"
            Layout.fillWidth: true
            visible: sheet.shell.recovered_files.copy_failed
            warns: true
            glyph: "\uE7BA"
            text: qsTr("Save the translations soon. No copy could be kept in case that the app is closed.")
        }
        PageNote {
            objectName: "list_note"
            Layout.fillWidth: true
            visible: text
            warns: sheet.queue.note_warns
            color: warns ? Theme.warnSoft : sheet.ai || sheet.queue.finished ? Theme.surface : Theme.sunken
            glyph: warns ? "\uE7BA" : "\uE73E"
            text: sheet.queue.note
            actionName: "list_note_action"
            action: sheet.queue.note_action === "folder" ? qsTr("Another folder…") : sheet.queue.note_action === "show" ? qsTr("Show") : ""
            onTextChanged: if (text && sheet.visible)
                Accessible.announce(text)
            onTriggered: sheet.queue.note_action === "folder" ? sheet.saveAll() : sheet.queue.show_in_folder(0)
        }
        ThemedCheck {
            objectName: "list_pictures"
            visible: sheet.queue.has_pictures
            Layout.fillWidth: true
            enabled: !sheet.busy && !sheet.queue.running
            text: qsTr("Translate images")
            checked: sheet.shell.file_controller.translates_pictures
            onToggled: sheet.shell.file_controller.translate_pictures(checked)
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.gap

            ActionButton {
                objectName: "list_clear"
                visible: !sheet.queue.running
                enabled: !sheet.busy
                quiet: true
                raised: sheet.ai || sheet.queue.finished
                glyph: "\uE894"
                text: sheet.narrow ? "" : qsTr("Clear the list")
                hint: text ? "" : qsTr("Clear the list")
                onClicked: sheet.queue.clear()
            }
            AiPrice {
                objectName: "ai_price"
                Layout.fillWidth: true
                prices: sheet.shell.ai_prices
                brief: sheet.narrow
                spent: !sheet.queue.waiting || sheet.queue.running ? sheet.queue.cost : ""
            }
            ActionButton {
                id: add
                objectName: "list_add"
                visible: !sheet.queue.running
                enabled: !sheet.busy
                quiet: true
                raised: sheet.ai || sheet.queue.finished
                glyph: "\uE710"
                text: sheet.narrow ? "" : qsTr("Add files…")
                hint: text ? "" : qsTr("Add files…")
                onClicked: sheet.addRequested()
            }
            ActionButton {
                id: cancel
                objectName: "list_cancel"
                visible: sheet.queue.running
                text: qsTr("Cancel all")
                onClicked: sheet.queue.cancel_all()
            }
            ActionButton {
                id: save
                objectName: "list_save"
                visible: !sheet.queue.running && sheet.queue.has_results
                enabled: sheet.queue.can_save
                primary: sheet.queue.finished && sheet.shell.file_controller.has_unsaved
                ai: sheet.ai
                quiet: !primary
                raised: true
                glyph: "\uE74E"
                text: qsTr("Save all…")
                hint: qsTr("Save all translations (Ctrl+S)")
                onClicked: sheet.saveAll()
            }
            HintArea {
                visible: !sheet.queue.running && sheet.queue.waiting > 0
                hint: sheet.translation.unavailable_text

                ActionButton {
                    id: start
                    objectName: "list_translate"
                    primary: true
                    ai: sheet.ai
                    enabled: sheet.translation.can_start
                    text: sheet.queue.stopped ? qsTr("Go on") : qsTr("Translate (%1)").arg(sheet.queue.waiting)
                    hint: sheet.translation.unavailable_text || qsTr("Translate the waiting files (Ctrl+Enter)")
                    onClicked: sheet.shell.translate()
                }
            }
        }
    }
}
