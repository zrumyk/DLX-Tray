pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

Item {
    id: page

    required property var shell
    readonly property var history: shell.history_page

    ColumnLayout {
        id: sidebar
        width: Math.round(Math.min(380, parent.width * 0.42))
        height: parent.height
        spacing: Theme.gap

        SearchBox {
            objectName: "history_search"
            Layout.fillWidth: true
            enabled: page.history.can_search
            placeholderText: qsTr("Search source text and translations")
            Accessible.name: qsTr("Search history")
            onTextChanged: page.history.search(text)
        }
        SelectableList {
            id: list
            objectName: "history_list"
            Layout.fillWidth: true
            Layout.fillHeight: true
            label: qsTr("Saved translations")
            model: page.history.model
            row: page.history.row
            onSelected: row => page.history.select(row)
            onOpened: page.history.open()
            onDeletePressed: page.history.delete()

            delegate: SelectableRow {
                id: entry

                required property string when
                required property string languages
                required property string source
                required property string target

                owner: list
                label: [when, languages, source, target].join(". ")

                Item {
                    width: parent.width
                    height: time.height

                    ThemedText {
                        id: time
                        text: entry.when
                        color: Theme.muted
                        font.pixelSize: Theme.smallText
                        Accessible.ignored: true
                    }
                    ElidedText {
                        anchors.left: time.right
                        anchors.leftMargin: Theme.gap
                        anchors.right: parent.right
                        text: entry.languages
                        horizontalAlignment: Text.AlignRight
                        color: Theme.muted
                        font.pixelSize: Theme.smallText
                        Accessible.ignored: true
                    }
                }
                ThemedText {
                    width: parent.width
                    text: entry.source
                    elide: Text.ElideRight
                    font.weight: Font.DemiBold
                    Accessible.ignored: true
                }
                ThemedText {
                    width: parent.width
                    text: entry.target
                    elide: Text.ElideRight
                    color: Theme.muted
                    Accessible.ignored: true
                }
            }
        }
        RowLayout {
            spacing: Theme.gap

            ElidedText {
                objectName: "history_message"
                Layout.fillWidth: true
                Layout.leftMargin: Theme.gapSmall
                text: page.history.message || qsTr("Entries: %1").arg(page.history.count)
                color: Theme.muted
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            ActionButton {
                objectName: "history_clear"
                dangerous: true
                enabled: page.history.can_clear
                text: qsTr("Clear all")
                onClicked: page.history.ask_to_clear()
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
            visible: page.history.row >= 0
            spacing: 0

            ElidedText {
                objectName: "history_heading"
                Layout.fillWidth: true
                Layout.margins: Theme.gapLarge
                Layout.leftMargin: Theme.gapLarge + Theme.gapSmall
                Layout.bottomMargin: 0
                text: page.history.heading
                color: Theme.muted
                font.pixelSize: Theme.noteText
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            PreviewText {
                paneName: "history_source"
                heading: qsTr("Source text")
                language: page.history.source_language
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            PreviewText {
                paneName: "history_target"
                heading: qsTr("Translation result")
                language: page.history.target_language
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.margins: 10
                spacing: Theme.gap

                Item {
                    Layout.fillWidth: true
                }
                ActionButton {
                    objectName: "history_delete"
                    dangerous: true
                    enabled: page.history.can_change
                    text: qsTr("Delete")
                    onClicked: page.history.delete()
                }
                ActionButton {
                    objectName: "history_open"
                    primary: true
                    enabled: page.history.can_change
                    text: page.width > 700 ? qsTr("Open in editors") : qsTr("Open")
                    onClicked: page.history.open()
                }
            }
        }
    }

    component PreviewText: ColumnLayout {
        id: preview

        required property string paneName
        required property string heading
        required property string language

        Layout.preferredHeight: 1
        spacing: 0

        ElidedText {
            Layout.fillWidth: true
            Layout.leftMargin: Theme.gapLarge + Theme.gapSmall
            Layout.topMargin: Theme.gapMedium
            text: preview.language
            color: Theme.muted
            font.pixelSize: Theme.noteText
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        TextPane {
            objectName: preview.paneName + "_pane"
            Layout.fillWidth: true
            Layout.fillHeight: true
            editorName: preview.paneName + "_text"
            label: preview.heading
            placeholder: ""
            readOnly: true
        }
    }
}
