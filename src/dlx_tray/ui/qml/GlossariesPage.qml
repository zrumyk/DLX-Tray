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
                    required property bool in_use

                    owner: list
                    label: name + ". " + languages + (in_use ? ". " + qsTr("In use") : "")

                    Icon {
                        // Beside both lines, which leave room for it.
                        parent: entry
                        visible: entry.in_use
                        anchors.right: parent.right
                        anchors.rightMargin: Theme.gapLarge
                        height: parent.height
                        text: "\uE73E"
                        color: Theme.accent
                    }
                    ElidedText {
                        width: parent.width - (entry.in_use ? 24 : 0)
                        text: entry.name
                        font.weight: Font.DemiBold
                        Accessible.ignored: true
                    }
                    ElidedText {
                        width: parent.width - (entry.in_use ? 24 : 0)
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
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: usage.height + 2 * Theme.gap
                    radius: Theme.radius
                    color: page.glossaries.is_used ? Theme.accentSoft : Theme.sunken
                    border.width: Theme.contrast ? 1 : 0
                    border.color: Theme.line

                    Icon {
                        x: Theme.gapMedium
                        height: parent.height
                        size: 14
                        text: page.glossaries.is_used ? "\uE73E" : "\uE946"
                        color: page.glossaries.is_used ? Theme.accent : Theme.muted
                    }
                    Column {
                        id: usage
                        x: 40
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - x - Theme.gapMedium

                        ThemedText {
                            objectName: "glossary_usage"
                            width: parent.width
                            wrapMode: Text.Wrap
                            text: page.glossaries.usage
                            font.weight: Font.DemiBold
                            Accessible.role: Accessible.StaticText
                            Accessible.name: text
                        }
                        ThemedText {
                            objectName: "glossary_usage_details"
                            width: parent.width
                            wrapMode: Text.Wrap
                            text: page.glossaries.usage_details
                            color: Theme.muted
                            font.pixelSize: Theme.noteText
                            Accessible.role: Accessible.StaticText
                            Accessible.name: text
                        }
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
                        id: useButton
                        objectName: "glossary_use"
                        visible: !page.glossaries.is_used
                        primary: true
                        enabled: page.glossaries.can_use
                        text: qsTr("Use")
                        onClicked: {
                            page.glossaries.use();
                            stopButton.forceActiveFocus(Qt.OtherFocusReason);
                        }
                    }
                    ActionButton {
                        id: stopButton
                        objectName: "glossary_clear"
                        visible: page.glossaries.is_used
                        enabled: page.glossaries.can_change
                        text: qsTr("Stop using")
                        onClicked: {
                            page.glossaries.stop_using();
                            if (useButton.enabled)
                                useButton.forceActiveFocus(Qt.OtherFocusReason);
                            else
                                list.takeFocus();
                        }
                    }
                }
            }
        }
    }
}
