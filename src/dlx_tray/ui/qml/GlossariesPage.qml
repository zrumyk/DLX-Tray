pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Dialogs
import QtQuick.Layouts

ColumnLayout {
    id: page

    required property var shell
    readonly property var glossaries: shell.glossaries_page

    spacing: Theme.gapMedium

    FileDialog {
        id: importDialog
        objectName: "import_dialog"
        title: qsTr("Import glossary")
        onVisibleChanged: page.shell.set_file_dialog_open(visible)
        nameFilters: [qsTr("Glossaries (*.csv *.tsv)")]
        onAccepted: page.glossaries.import_file(selectedFile)
    }
    FileDialog {
        id: exportDialog
        objectName: "export_dialog"
        fileMode: FileDialog.SaveFile
        title: qsTr("Export glossary")
        onVisibleChanged: page.shell.set_file_dialog_open(visible)
        nameFilters: [qsTr("CSV glossary (*.csv)"), qsTr("TSV glossary (*.tsv)")]
        onAccepted: page.glossaries.export_file(selectedFile, selectedNameFilter.index === 1)
    }
    Rectangle {
        Layout.fillWidth: true
        implicitHeight: note.implicitHeight + 2 * Theme.gapMedium
        visible: !page.shell.ai_tools.available
        radius: Theme.panelRadius
        color: Theme.warnSoft

        Icon {
            x: Theme.gapLarge
            height: parent.height
            text: "\uE946"
            color: Theme.warn
        }
        ThemedText {
            id: note
            objectName: "glossaries_note"
            anchors.verticalCenter: parent.verticalCenter
            x: 42
            width: parent.width - x - Theme.gapLarge
            text: qsTr("Glossaries work only in AI mode, which is off for now. You can still edit, import and export them.")
            wrapMode: Text.Wrap
        }
    }
    Item {
        Layout.fillWidth: true
        Layout.fillHeight: true

        ColumnLayout {
            id: sidebar
            width: Math.round(Math.min(290, parent.width * 0.42))
            height: parent.height
            spacing: Theme.gap

            SelectableList {
                id: list
                objectName: "glossary_list"
                Layout.fillWidth: true
                Layout.fillHeight: true
                rowHeight: 60
                label: qsTr("Saved glossaries")
                model: page.glossaries.model
                row: page.glossaries.row
                onSelected: row => page.glossaries.select(row)
                onOpened: page.glossaries.edit()
                onDeletePressed: page.glossaries.ask_to_delete()

                delegate: SelectableRow {
                    id: entry

                    required property string name
                    required property string languages

                    owner: list
                    label: name + ". " + languages

                    ElidedText {
                        width: parent.width
                        text: entry.name
                        font.weight: Font.DemiBold
                        Accessible.ignored: true
                    }
                    ElidedText {
                        width: parent.width
                        text: entry.languages
                        color: Theme.muted
                        font.pixelSize: Theme.noteText
                        Accessible.ignored: true
                    }
                }
            }
            ElidedText {
                objectName: "glossary_message"
                Layout.fillWidth: true
                Layout.leftMargin: Theme.gapSmall
                visible: text
                text: page.glossaries.message
                color: Theme.muted
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            Flow {
                Layout.fillWidth: true
                spacing: Theme.gap

                ActionButton {
                    objectName: "glossary_create"
                    enabled: page.glossaries.can_create
                    glyph: "\uE710"
                    text: qsTr("Create…")
                    onClicked: page.glossaries.create()
                }
                ActionButton {
                    objectName: "glossary_import"
                    enabled: page.glossaries.can_create
                    text: qsTr("Import…")
                    onClicked: importDialog.open()
                }
            }
        }
        Rectangle {
            anchors.left: sidebar.right
            anchors.leftMargin: Theme.gapMedium
            anchors.right: parent.right
            height: parent.height
            radius: Theme.panelRadius
            color: Theme.surface
            border.color: Theme.line

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: Theme.gapLarge
                visible: page.glossaries.row >= 0
                spacing: Theme.gapMedium

                ColumnLayout {
                    spacing: 2

                    ElidedText {
                        objectName: "glossary_title"
                        Layout.fillWidth: true
                        text: page.glossaries.name
                        font.pixelSize: Theme.titleText
                        font.weight: Font.DemiBold
                        Accessible.role: Accessible.Heading
                        Accessible.name: text
                    }
                    ElidedText {
                        objectName: "glossary_details"
                        Layout.fillWidth: true
                        text: page.glossaries.details
                        color: Theme.muted
                        font.pixelSize: Theme.noteText
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                    ElidedText {
                        Layout.fillWidth: true
                        visible: text
                        text: page.glossaries.description
                        color: Theme.muted
                        font.pixelSize: Theme.noteText
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                }
                TermList {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    prefix: "shown_"
                    model: page.glossaries.terms
                }
                Flow {
                    Layout.fillWidth: true
                    spacing: Theme.gap

                    ActionButton {
                        objectName: "glossary_edit"
                        enabled: page.glossaries.can_change
                        text: qsTr("Edit…")
                        onClicked: page.glossaries.edit()
                    }
                    ActionButton {
                        objectName: "glossary_export"
                        enabled: page.glossaries.can_change
                        text: qsTr("Export…")
                        onClicked: exportDialog.open()
                    }
                    ActionButton {
                        objectName: "glossary_delete"
                        dangerous: true
                        enabled: page.glossaries.can_change
                        text: qsTr("Delete…")
                        onClicked: page.glossaries.ask_to_delete()
                    }
                    ActionButton {
                        objectName: "glossary_use"
                        enabled: page.glossaries.can_use
                        text: qsTr("Use for translation")
                        onClicked: page.glossaries.use()
                    }
                    ActionButton {
                        objectName: "glossary_clear"
                        visible: page.glossaries.active_name
                        enabled: page.glossaries.can_create
                        text: qsTr("Stop using %1").arg(page.glossaries.active_name)
                        onClicked: page.glossaries.stop_using()
                    }
                }
            }
        }
    }
}
