pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Dialogs
import QtQuick.Layouts

// A file as a thing: the original at the left, the translated one at the right. The text is not shown.
Item {
    id: page

    required property var shell
    readonly property var translation: shell.translation_controller
    readonly property var file: shell.file_controller
    // Whether this page translates with AI.
    readonly property bool ai: shell.ai_tools.ai_pages.includes("files")

    readonly property bool lists: file.file_queue.active
    readonly property bool empty: !file.file_name && !file.opening_name && !lists
    // Without an open file the page shows what an earlier start has left.
    readonly property bool recovers: empty && shell.recovered_files.files.length > 0
    readonly property bool finished: ["unsaved", "saved"].includes(file.progress)
    readonly property bool working: file.progress === "translating"
    // Whether AI works on the open file.
    readonly property bool asksAi: working && shell.ai_work.running
    readonly property bool outdated: finished && (file.other_language || shell.file_term_changes.differs || shell.file_made_differently)
    // Several notes can need more height than a small window has.
    readonly property real neededHeight: lists ? (files.item as FileList)?.neededHeight ?? 0 : recovers ? (recovered.item as RecoveredFiles)?.neededHeight ?? 0 : Theme.sheetHead + 14 + (empty ? place.neededHeight : resultColumn.implicitHeight)
    // Whether a file is held over the window.
    property bool dropping: false
    // How many of them.
    property int dropped: 1
    // The finished part of the translation.
    readonly property real done: {
        const operations = shell.operations_controller;
        return operations.maximum ? operations.value / operations.maximum : 0;
    }

    property string lastName

    // The key of the listed file whose notes are shown, -1 for the only file, or 0.
    property int notesOf: 0
    readonly property var notes: {
        // A file can be translated again or go away.
        const list = file.file_queue.has_results;
        return notesOf > 0 ? lists && list ? file.file_queue.notes_of(notesOf) : [] : notesOf < 0 && !lists ? file.notes : [];
    }
    readonly property bool showsNotes: notes.length > 0
    // The notes of the next translation must not cover its file.
    onShowsNotesChanged: if (!showsNotes)
        Qt.callLater(forgetNotes)
    readonly property bool beside: width >= Theme.notesBesideWidth
    // A narrow window shows either the files or the notes.
    readonly property bool showsFiles: !showsNotes || beside
    readonly property real room: showsNotes && beside ? width - notesPanel.width - Theme.gapMedium : width

    function openNotes(key: int): void {
        notesOf = notesOf === key ? 0 : key;
        if (showsNotes && !beside)
            Qt.callLater(notesPanel.takeFocus);
    }
    function forgetNotes(): void {
        if (showsNotes)
            return;
        notesOf = 0;
        if (!notesPanel.held)
            return;
        if (lists)
            (files.item as FileList)?.takeFocus();
        else if (asksAi)
            aiProgress.takeFocus();
        else
            translate.forceActiveFocus(Qt.OtherFocusReason);
    }
    function closeNotes(): void {
        notesOf = 0;
        if (lists)
            (files.item as FileList)?.takeFocus();
        else
            notesButton.forceActiveFocus(Qt.OtherFocusReason);
    }

    signal opening
    signal glossariesRequested

    Connections {
        target: page.file
        function onChanged(): void {
            // The button that closed the file is gone.
            if (page.lastName && !page.file.file_name && page.visible)
                openButton.forceActiveFocus(Qt.OtherFocusReason);
            page.lastName = page.file.file_name;
        }
    }

    Connections {
        target: page.shell
        function onSave_requested(): void {
            page.saveFile();
        }
    }
    onRecoversChanged: {
        // The buttons of the other view are gone.
        if (visible && !recovers && empty)
            openButton.forceActiveFocus(Qt.OtherFocusReason);
    }

    onListsChanged: {
        // The buttons of the other view are gone.
        if (visible)
            Qt.callLater(() => page.lists ? (files.item as FileList)?.takeFocus() : openButton.forceActiveFocus(Qt.OtherFocusReason));
    }

    function chooseFile(): void {
        openDialog.open();
    }

    FileDialog {
        id: openDialog
        objectName: "open_dialog"
        title: qsTr("Open files")
        fileMode: FileDialog.OpenFiles
        onVisibleChanged: page.shell.set_file_dialog_open(visible)
        nameFilters: [qsTr("Supported files (*.docx *.pptx *.xlsx *.pdf *.txt *.md *.markdown *.srt)")]
        onAccepted: {
            page.opening();
            page.shell.open_files(selectedFiles);
        }
    }
    FileDialog {
        id: saveDialog
        objectName: "save_dialog"
        fileMode: FileDialog.SaveFile
        title: qsTr("Save translation")
        onVisibleChanged: page.shell.set_file_dialog_open(visible)
        nameFilters: page.shell.save_filters
        onAccepted: page.shell.save_file(selectedFile, selectedNameFilter.index)
        onRejected: page.shell.save_rejected()
    }
    // Most files never need it.
    Loader {
        active: page.shell.left_shown
        sourceComponent: LeftDialog {
            parts: page.shell.left_parts
            visible: true
            onAnswered: page.shell.show_left(false)
        }
    }
    Shortcut {
        sequences: [StandardKey.Open]
        enabled: page.translation.can_choose_languages && !page.shell.dialog_open && !page.shell.settings_page.dirty
        onActivated: page.chooseFile()
    }
    Shortcut {
        sequences: [StandardKey.Save]
        enabled: (page.lists ? page.file.file_queue.can_save : page.file.can_save) && !page.shell.dialog_open
        onActivated: page.saveFile()
    }

    function saveFile(): void {
        if (lists) {
            (files.item as FileList).saveAll();
            return;
        }
        saveDialog.selectedFile = page.shell.suggested_url();
        // The chosen format is the first one, whatever the last dialog had.
        saveDialog.selectedNameFilter.index = 0;
        saveDialog.open();
    }

    // Almost every start has nothing to offer.
    Loader {
        id: recovered
        active: page.recovers
        anchors.fill: parent
        sourceComponent: RecoveredFiles {
            shell: page.shell
            onOpenRequested: page.chooseFile()
        }
        onLoaded: if (page.visible)
            (item as RecoveredFiles).takeFocus()
    }
    Loader {
        id: files
        active: page.lists
        visible: page.showsFiles
        width: page.room
        height: parent.height
        sourceComponent: FileList {
            shell: page.shell
            notesOf: page.notesOf
            onNotesRequested: key => page.openNotes(key)
            onAddRequested: page.chooseFile()
            onGlossariesRequested: page.glossariesRequested()
        }
    }
    Rectangle {
        id: sourceSheet
        visible: !page.recovers && !page.lists && page.showsFiles
        width: Math.floor((page.room - Theme.sheetGap) / 2)
        height: parent.height
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.line

        LanguageHeading {
            objectName: "source_languages"
            x: Theme.gap
            y: 8
            most: parent.width - x - 26 - (tools.visible ? tools.width : 0)
            label: qsTr("Source language")
            model: page.shell.source_languages
            code: page.translation.source_code
            enabled: page.translation.can_choose_languages
            detected: page.shell.source_languages.find(item => item.code === page.translation.detected_code)?.name ?? ""
            onChosen: code => page.translation.choose_source(code)
        }
        Row {
            id: tools
            visible: page.file.file_name
            anchors.right: parent.right
            anchors.rightMargin: 22
            y: 10

            ActionButton {
                objectName: "open_another"
                quiet: true
                enabled: page.translation.can_choose_languages
                glyph: "\uE8E5"
                text: sourceSheet.width > 520 ? qsTr("Open another…") : ""
                hint: text ? "" : qsTr("Open another…")
                onClicked: page.chooseFile()
            }
            ActionButton {
                objectName: "close_file"
                quiet: true
                enabled: page.file.can_close
                glyph: "\uE711"
                glyphColor: Theme.muted
                hint: qsTr("Close file")
                onClicked: page.shell.close_file()
            }
        }
        Rectangle {
            id: place
            readonly property real neededHeight: placeColumn.implicitHeight + 2 * Theme.gapMedium
            visible: page.empty
            anchors.fill: parent
            anchors.margins: 14
            anchors.topMargin: Theme.sheetHead
            radius: 10
            color: page.dropping ? Theme.accentSoft : Theme.sunken
            border.width: page.dropping ? 2 : 1
            border.color: page.dropping ? Theme.accent : Theme.control

            ColumnLayout {
                id: placeColumn
                anchors.centerIn: parent
                width: Math.min(parent.width - 2 * Theme.gapLarge, 440)
                spacing: Theme.gapMedium

                Icon {
                    Layout.alignment: Qt.AlignHCenter
                    text: "\uE8E5"
                    size: 34
                    color: Theme.accent
                }
                ThemedText {
                    Layout.fillWidth: true
                    text: page.dropping ? page.dropped > 1 ? qsTr("Drop to add the files: %1").arg(page.dropped) : qsTr("Drop the file to open it") : qsTr("Drop one or more files here")
                    font.family: Theme.displayFont
                    font.pixelSize: 20
                    font.weight: Font.DemiBold
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                }
                ThemedText {
                    Layout.fillWidth: true
                    opacity: page.dropping ? 0 : 1
                    text: qsTr("DOCX, PPTX, XLSX, Markdown, SRT and TXT keep their format. PDF is saved as DOCX, TXT or PDF.")
                    color: Theme.muted
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                }
                ActionButton {
                    id: openButton
                    objectName: "open_file"
                    Layout.alignment: Qt.AlignHCenter
                    opacity: page.dropping ? 0 : 1
                    primary: true
                    enabled: page.translation.can_choose_languages
                    text: qsTr("Open files…")
                    onClicked: page.chooseFile()
                }
                PageNote {
                    objectName: "file_problem"
                    Layout.fillWidth: true
                    visible: page.file.problem && page.empty
                    warns: true
                    glyph: "\uE7BA"
                    text: page.file.problem
                }
            }
        }
        ColumnLayout {
            visible: !page.empty
            anchors.fill: parent
            anchors.margins: 14
            anchors.topMargin: Theme.sheetHead
            spacing: 14

            FileCard {
                id: sourceCard
                Layout.fillWidth: true
                Layout.fillHeight: true
                prefix: "file_"
                otherRoom: resultCard.room
                kind: page.file.kind
                vague: !page.file.file_name
                name: page.file.file_name || page.file.opening_name
                line: page.file.file_name ? page.file.details : qsTr("Opening file…")
                // The translation keeps its drawing with another name or format.
                onNameChanged: if (name)
                    present()
            }
            PageNote {
                objectName: "file_only_pictures"
                Layout.fillWidth: true
                visible: page.file.only_pictures
                warns: page.file.needs_pictures
                glyph: warns ? "\uE7BA" : "\uE946"
                text: page.file.needs_pictures ? qsTr("This file has no text, only images. To translate it, tick the box below.") : qsTr("This file has no text, only images.")
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.gap

                ThemedCheck {
                    objectName: "file_pictures"
                    visible: page.file.pictures > 0
                    Layout.fillWidth: true
                    enabled: !page.shell.operations_controller.is_busy
                    text: qsTr("Translate images")
                    checked: page.file.translates_pictures
                    onToggled: page.file.translate_pictures(checked)
                }
                AiPrice {
                    objectName: "ai_price"
                    visible: !page.file.pictures
                    Layout.fillWidth: true
                    prices: page.shell.ai_prices
                    brief: sourceSheet.width < 470
                }
                HintArea {
                    Layout.alignment: Qt.AlignRight
                    hint: page.translation.unavailable_text

                    ActionButton {
                        id: translate
                        objectName: "file_translate"
                        primary: page.file.progress === "new"
                        ai: page.ai
                        enabled: page.translation.in_file && page.translation.can_translate && !page.file.needs_pictures
                        text: page.finished ? qsTr("Translate again") : qsTr("Translate")
                        hint: page.translation.unavailable_text || qsTr("Translate (Ctrl+Enter)")
                        onClicked: page.shell.translate()
                    }
                }
            }
            ThemedText {
                objectName: "file_pictures_note"
                visible: page.file.pictures > 0
                Layout.fillWidth: true
                Layout.topMargin: -6
                text: qsTr("The images stay on this computer. Only their text is sent.")
                color: Theme.muted
                font.pixelSize: Theme.noteText
                wrapMode: Text.Wrap
            }
            AiPrice {
                objectName: "ai_price_pictures"
                visible: page.file.pictures > 0 && text
                Layout.fillWidth: true
                Layout.topMargin: -6
                prices: page.shell.ai_prices
            }
        }
    }
    Rectangle {
        id: resultSheet
        visible: !page.recovers && !page.lists && page.showsFiles
        x: sourceSheet.width + Theme.sheetGap
        width: page.room - x
        height: parent.height
        radius: Theme.panelRadius
        color: Theme.result
        border.width: Theme.contrast ? 1 : 0
        border.color: Theme.line

        AiTint {
            shown: page.ai
        }

        AiHem {
            shown: page.ai && !page.asksAi && !fileProblem.shown
            paid: page.file.is_paid
        }

        ResultHead {
            width: parent.width
            shell: page.shell
            onGlossariesRequested: page.glossariesRequested()
        }
        ThemedText {
            visible: page.empty
            x: Theme.resultMargin
            y: Theme.sheetHead + Theme.gapSmall
            text: qsTr("Translation")
            font.pixelSize: Theme.readingText
            color: Theme.muted
            Accessible.ignored: true
        }
        ColumnLayout {
            id: resultColumn
            visible: !page.empty
            anchors.fill: parent
            anchors.margins: 14
            anchors.topMargin: Theme.sheetHead
            spacing: Theme.gap

            FileCard {
                id: resultCard
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 200
                Layout.bottomMargin: 14 - Theme.gap
                prefix: "result_"
                otherRoom: sourceCard.room
                kind: page.file.result_kind
                vague: !page.finished && !page.working
                filled: page.finished ? 1 : page.working ? page.done : 0
                translated: page.finished
                name: page.finished || page.working ? page.file.result_name : ""
                line: {
                    if (page.working && page.file.reading)
                        return page.file.reading;
                    if (page.working)
                        return page.shell.operations_controller.maximum && page.shell.operations_controller.can_cancel ? qsTr("Translating… %1%").arg(Math.floor(100 * page.done)) : page.shell.operations_controller.text;
                    if (!page.finished)
                        return qsTr("The translated file will appear here");
                    return [page.file.progress === "saved" ? qsTr("Translation saved.") : qsTr("Translated. Not saved yet."), page.file.cost].filter(part => part).join(" · ");
                }
                lineColor: page.file.progress === "unsaved" ? Theme.warn : Theme.muted

                AiWaves {
                    objectName: "file_waves"
                    visible: page.asksAi && !Theme.contrast
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.leftMargin: 8
                    anchors.rightMargin: 8
                    height: 12
                    moving: !fileProblem.shown
                    flat: fileProblem.shown
                    paid: page.shell.ai_work.paid
                }
            }
            AiProblem {
                id: fileProblem
                objectName: "file_ai_problem"
                Layout.fillWidth: true
                visible: shown
                shell: page.shell
                place: "files"
                onAnswered: goesOn => {
                    if (goesOn)
                        aiProgress.takeFocus();
                    else
                        translate.forceActiveFocus(Qt.OtherFocusReason);
                }
            }
            PageNote {
                objectName: "file_problem"
                Layout.fillWidth: true
                visible: page.file.problem && !page.empty
                warns: true
                glyph: "\uE7BA"
                text: page.file.problem
            }
            PageNote {
                objectName: "file_copy_failed"
                Layout.fillWidth: true
                visible: page.file.progress === "unsaved" && page.shell.recovered_files.copy_failed
                warns: true
                glyph: "\uE7BA"
                text: qsTr("Save this translation soon. No copy could be kept in case that the app is closed.")
            }
            PageNote {
                objectName: "file_skipped"
                Layout.fillWidth: true
                visible: page.file.skipped > 0
                warns: true
                glyph: "\uE7BA"
                text: qsTr("Parts left in the source language: %1. The file is not translated completely.").arg(page.file.skipped)
            }
            PageNote {
                objectName: "file_left"
                Layout.fillWidth: true
                visible: page.finished && page.file.left.length > 0
                warns: true
                glyph: "\uE7BA"
                text: qsTr("Not translated: %1.").arg(page.file.left.map(part => qsTr("%1: %2").arg(part.name).arg(part.count)).join(", "))
                action: qsTr("Details")
                actionName: "file_left_details"
                onTriggered: page.shell.show_left(true)
            }
            PageNote {
                objectName: "file_pictures_done"
                Layout.fillWidth: true
                visible: page.finished && page.file.pictures_translated >= 0
                glyph: "\uE91B"
                text: qsTr("Images translated: %1 of %2.").arg(page.file.pictures_translated).arg(page.file.pictures)
                action: page.file.pictures_left.length ? qsTr("Details") : ""
                actionName: "file_pictures_details"
                onTriggered: page.shell.show_left(true)
            }
            PageNote {
                objectName: "file_formulas"
                Layout.fillWidth: true
                visible: page.file.compares_words
                warns: true
                glyph: "\uE7BA"
                text: qsTr("Formulas are not changed. Some look for words in the cells, so check their results.")
            }
            PageNote {
                objectName: "file_pdf"
                Layout.fillWidth: true
                visible: page.file.kind === "pdf" && !page.file.only_pictures && (!page.finished || page.file.pictures_translated >= 0)
                warns: page.finished && page.file.format === ".pdf"
                glyph: warns ? "\uE7BA" : "\uE946"
                text: {
                    if (!page.finished)
                        return page.file.translates_pictures && page.file.pictures ? qsTr("The whole translation can be saved as DOCX, and the PDF with translated images.") : qsTr("The translation of a PDF can be saved as DOCX or TXT.");
                    if (page.file.format === ".pdf")
                        return qsTr("In the PDF only the images are translated, and its text stays in the original language. The DOCX has the whole translation.");
                    if (page.file.format === ".txt")
                        return qsTr("The TXT has no images.");
                    return page.file.places_pictures ? qsTr("The images stand in the DOCX in their order, not in the same places as in the PDF.") : qsTr("The DOCX has the text of the scanned pages, not their images.");
                }
            }
            PageNote {
                objectName: "file_outdated"
                Layout.fillWidth: true
                visible: page.outdated && !page.shell.operations_controller.is_busy
                glyph: page.file.other_language ? "\uE774" : "\uE82D"
                text: page.file.other_target ? qsTr("Language of this translation: %1.").arg(page.shell.file_target) : page.file.other_language ? qsTr("Another source language is chosen. This is the last translation.") : page.shell.file_made_differently || qsTr("Translated with other terms.")
                action: qsTr("Translate again")
                actionName: "file_translate_again"
                actionEnabled: page.translation.can_translate
                onTriggered: page.shell.translate()
            }
            PageNote {
                objectName: "file_terms"
                Layout.fillWidth: true
                visible: page.file.lacks_terms && !page.outdated
                glyph: "\uE82D"
                text: qsTr("Some glossary terms were not used.")
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.controlHeight
                spacing: Theme.gap

                ProgressLine {
                    id: progress
                    visible: page.working && !page.asksAi
                    Layout.fillWidth: true
                    Layout.rightMargin: Theme.gapSmall
                    operations: page.shell.operations_controller
                }
                AiProgress {
                    id: aiProgress
                    onEnded: translate.forceActiveFocus(Qt.OtherFocusReason)
                    visible: page.asksAi
                    Layout.fillWidth: true
                    work: page.shell.ai_work
                    operations: page.shell.operations_controller
                }
                ActionButton {
                    objectName: "cancel"
                    visible: page.working && !page.asksAi
                    enabled: page.shell.operations_controller.can_cancel
                    quiet: true
                    raised: true
                    text: qsTr("Cancel")
                    onClicked: page.shell.operations_controller.cancel()
                }
                OptionPicker {
                    objectName: "file_format"
                    visible: page.finished && page.file.formats.length > 1
                    enabled: page.file.can_save
                    Layout.fillWidth: true
                    Layout.minimumWidth: 78
                    Layout.maximumWidth: 250
                    listWidth: 250
                    label: qsTr("Format")
                    // Without room the letters of the format are enough.
                    displayText: width < 170 && currentValue ? currentValue.slice(1).toUpperCase() : currentText
                    model: page.file.formats
                    code: page.file.format
                    onChosen: code => page.file.choose_format(code)
                }
                ElidedText {
                    // A single format is no choice.
                    visible: page.finished && page.file.formats.length === 1
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.maximumWidth: implicitWidth
                    Layout.leftMargin: Theme.gap
                    text: page.file.formats[0]?.name ?? ""
                    color: Theme.muted
                    font.pixelSize: Theme.noteText
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                }
                Item {
                    visible: !page.working
                    Layout.fillWidth: true
                    Layout.preferredWidth: 0
                }
                ActionButton {
                    id: notesButton
                    objectName: "file_notes"
                    visible: page.finished && page.file.notes.length > 0
                    // A narrow sheet keeps the letters of the format readable.
                    horizontalPadding: resultSheet.width > 380 ? 14 : 6
                    quiet: true
                    raised: true
                    current: page.notesOf < 0
                    glyph: "\uE70B"
                    glyphColor: Theme.ai
                    text: resultSheet.width > 480 ? qsTr("Notes: %1").arg(page.file.notes.length) : page.file.notes.length
                    hint: qsTr("Notes for this file")
                    onClicked: page.openNotes(-1)
                }
                ActionButton {
                    objectName: "show_in_folder"
                    visible: page.file.progress === "saved"
                    quiet: true
                    raised: true
                    glyph: "\uE838"
                    text: resultSheet.width > 560 ? qsTr("Show in folder") : ""
                    hint: text ? "" : qsTr("Show in folder")
                    onClicked: page.file.show_in_folder()
                }
                ActionButton {
                    objectName: "save_file"
                    visible: page.finished
                    primary: page.file.progress === "unsaved" && !page.outdated
                    ai: page.ai
                    raised: true
                    enabled: page.file.can_save
                    glyph: resultSheet.width > 380 || !notesButton.visible ? "\uE74E" : ""
                    text: qsTr("Save…")
                    hint: qsTr("Save the translation (Ctrl+S)")
                    onClicked: page.saveFile()
                }
            }
        }
    }
    NotesPanel {
        id: notesPanel
        visible: page.showsNotes
        prefix: "file_"
        anchors.right: parent.right
        width: page.beside ? Math.min(chosenWidth, largestWidth) : parent.width
        height: parent.height
        beside: page.beside
        largestWidth: Math.max(200, page.width - 2 * Theme.leastSheetWidth - Theme.sheetGap - Theme.gapMedium)
        ofFile: true
        notes: page.notes
        onClosed: page.closeNotes()
    }
    HintArea {
        visible: !page.recovers && !page.lists && page.showsFiles
        x: sourceSheet.width + (Theme.sheetGap - width) / 2
        y: 8
        hint: swap.hint

        SwapButton {
            id: swap
            objectName: "swap"
            enabled: false
            hint: qsTr("Only the languages of a text can be swapped.")
        }
    }
}
