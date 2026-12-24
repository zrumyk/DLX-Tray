import QtQuick
import QtQuick.Dialogs
import QtQuick.Layouts

Item {
    id: page

    required property var shell
    readonly property var translation: shell.translation_controller
    readonly property var file: shell.file_controller

    readonly property real neededHeight: {
        if (!file.file_name)
            return 180;
        const shown = notes.visible && width < Theme.notesBesideWidth ? notes.Layout.preferredHeight + Theme.gapMedium : 0;
        return header.implicitHeight + Theme.gapMedium + panes.Layout.minimumHeight + shown;
    }

    signal opening
    signal glossariesRequested

    Connections {
        target: page.file
        function onChanged(): void {
            // The button that closed the file is gone.
            if (!page.file.file_name && page.visible)
                openButton.forceActiveFocus(Qt.OtherFocusReason);
        }
    }

    function chooseFile(): void {
        openDialog.open();
    }

    FileDialog {
        id: openDialog
        objectName: "open_dialog"
        title: qsTr("Open file")
        onVisibleChanged: page.shell.set_file_dialog_open(visible)
        nameFilters: [qsTr("Supported files (*.docx *.pptx *.xlsx *.pdf *.txt *.md *.markdown *.srt)")]
        onAccepted: {
            page.opening();
            page.shell.open_file(selectedFile);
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
    }
    Shortcut {
        sequences: [StandardKey.Open]
        enabled: page.translation.can_choose_languages && !page.shell.dialog_open && !page.shell.settings_page.dirty
        onActivated: page.chooseFile()
    }
    Shortcut {
        sequences: [StandardKey.Save]
        enabled: page.file.can_save && !page.shell.dialog_open
        onActivated: page.saveFile()
    }

    function saveFile(): void {
        saveDialog.selectedFile = page.shell.suggested_url();
        saveDialog.open();
    }

    Rectangle {
        anchors.fill: parent
        visible: !page.file.file_name
        radius: Theme.panelRadius
        color: Theme.sunken
        border.color: Theme.control

        ColumnLayout {
            anchors.centerIn: parent
            width: Math.min(parent.width - 2 * Theme.gapHuge, 520)
            spacing: Theme.gapMedium

            Icon {
                Layout.alignment: Qt.AlignHCenter
                text: "\uE8E5"
                size: 34
                color: Theme.accent
            }
            ThemedText {
                Layout.fillWidth: true
                text: qsTr("Drop a file here")
                font.pixelSize: Theme.titleText
                font.weight: Font.DemiBold
                horizontalAlignment: Text.AlignHCenter
            }
            ThemedText {
                Layout.fillWidth: true
                text: qsTr("DOCX, PPTX, XLSX, Markdown, SRT and TXT keep their format. PDF is saved as DOCX or TXT.")
                color: Theme.muted
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
            }
            ActionButton {
                id: openButton
                objectName: "open_file"
                Layout.alignment: Qt.AlignHCenter
                primary: true
                enabled: page.translation.can_choose_languages
                text: qsTr("Open file…")
                onClicked: page.chooseFile()
            }
        }
    }
    ColumnLayout {
        anchors.fill: parent
        visible: page.file.file_name
        spacing: Theme.gapMedium

        Rectangle {
            id: header
            Layout.fillWidth: true
            implicitHeight: 64
            radius: Theme.panelRadius
            color: Theme.surface
            border.color: Theme.line

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: Theme.gapLarge
                anchors.rightMargin: Theme.gapMedium
                spacing: Theme.gap

                Icon {
                    visible: page.width > 700
                    Layout.rightMargin: Theme.gapSmall
                    text: "\uE8A5"
                    size: 24
                    color: Theme.accent
                }
                ColumnLayout {
                    spacing: 0

                    ElidedText {
                        objectName: "file_name"
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        text: page.file.file_name
                        elide: Text.ElideMiddle
                        font.weight: Font.DemiBold
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                    ElidedText {
                        objectName: "file_progress"
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        text: page.file.progress === "unsaved" ? qsTr("Translated. Not saved yet.") : page.file.progress === "saved" ? qsTr("Translation saved.") : qsTr("Not translated yet")
                        color: page.file.progress === "unsaved" ? Theme.warn : Theme.muted
                        font.pixelSize: Theme.noteText
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                }
                ActionButton {
                    objectName: "open_another"
                    enabled: page.translation.can_choose_languages
                    text: page.width > 700 ? qsTr("Open another…") : ""
                    glyph: text ? "" : "\uE8E5"
                    hint: text ? "" : qsTr("Open another…")
                    onClicked: page.chooseFile()
                }
                ActionButton {
                    objectName: "close_file"
                    enabled: page.file.can_close
                    text: page.width > 700 ? qsTr("Close file") : ""
                    glyph: text ? "" : "\uE711"
                    hint: text ? "" : qsTr("Close file")
                    onClicked: page.shell.close_file()
                }
                ActionButton {
                    objectName: "save_file"
                    primary: page.file.progress === "unsaved"
                    enabled: page.file.can_save
                    glyph: "\uE74E"
                    text: qsTr("Save translation…")
                    onClicked: page.saveFile()
                }
            }
        }
        WarningNote {
            objectName: "file_formulas"
            Layout.fillWidth: true
            visible: page.file.compares_words
            text: qsTr("Formulas are not changed. Some look for words in the cells, so check their results.")
        }
        Rectangle {
            objectName: "file_terms"
            Layout.fillWidth: true
            visible: page.file.lacks_terms
            implicitHeight: Theme.controlHeight + Theme.gapSmall
            radius: Theme.radius
            color: Theme.accentSoft
            border.width: Theme.contrast ? 1 : 0
            border.color: Theme.line

            Icon {
                x: Theme.gapMedium
                height: parent.height
                text: "\uE82D"
                size: 14
                color: Theme.accent
            }
            ElidedText {
                x: 40
                width: parent.width - x - Theme.gapMedium
                height: parent.height
                text: qsTr("Some glossary terms were not used.")
                font.pixelSize: Theme.noteText
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
        }
        GridLayout {
            // A narrow window has no room for a third column.
            columns: page.width < Theme.notesBesideWidth ? 1 : 2
            columnSpacing: Theme.gapMedium
            rowSpacing: Theme.gapMedium

            TextPanes {
                id: panes
                Layout.minimumHeight: 260
                Layout.fillWidth: true
                Layout.fillHeight: true
                shell: page.shell
                active: page.translation.in_file
                prefix: "file_"
                editable: false
                translateFirst: page.file.progress === "new"
                onCopyRequested: page.shell.copy_file_result()
                onGlossariesRequested: page.glossariesRequested()
                onInspected: (position, inSource) => page.shell.file_notes.inspect(position, inSource)
            }
            NotesPanel {
                id: notes
                Layout.fillWidth: page.width < Theme.notesBesideWidth
                Layout.fillHeight: page.width >= Theme.notesBesideWidth
                beside: page.width >= Theme.notesBesideWidth
                // The texts keep room for their buttons.
                largestWidth: Math.max(200, page.width - 2 * Theme.leastSheetWidth - Theme.sheetGap - Theme.gapMedium)
                Layout.preferredWidth: Math.min(chosenWidth, largestWidth)
                Layout.preferredHeight: 150
                prefix: "file_"
                controller: page.shell.file_notes
                tools: page.shell.ai_tools
            }
        }
    }
}
