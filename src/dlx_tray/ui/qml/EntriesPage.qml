pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// A searched list of translations with a preview of the selected one.
Item {
    id: page

    required property var entries
    // The start of the object names.
    required property string name
    required property string listLabel
    required property string searchLabel
    required property string searchHint
    required property string countText
    // Buttons under the list and before those of the preview.
    property alias listActions: listBar.data
    property alias entryActions: actions.data

    signal deleteRequested

    ColumnLayout {
        id: sidebar
        width: Math.round(Math.min(380, parent.width * 0.42))
        height: parent.height
        spacing: Theme.gap

        SearchBox {
            objectName: page.name + "_search"
            Layout.fillWidth: true
            enabled: page.entries.can_search
            placeholderText: page.searchHint
            Accessible.name: page.searchLabel
            onTextChanged: page.entries.search(text)
        }
        SelectableList {
            id: list
            objectName: page.name + "_list"
            Layout.fillWidth: true
            Layout.fillHeight: true
            label: page.listLabel
            model: page.entries.model
            row: page.entries.row
            onSelected: row => page.entries.select(row)
            onOpened: page.entries.open()
            onDeletePressed: page.deleteRequested()

            delegate: SelectableRow {
                id: entry

                required property string when
                required property string languages
                required property string source
                required property string target
                required property bool saved

                owner: list
                label: [saved ? qsTr("Saved") : "", when, languages, source, target].filter(Boolean).join(". ")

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
                    Icon {
                        id: star
                        visible: entry.saved
                        anchors.left: time.right
                        anchors.leftMargin: visible ? Theme.gap : 0
                        width: visible ? size : 0
                        height: time.height
                        size: 12
                        text: "\uE735"
                        color: Theme.accent
                    }
                    ElidedText {
                        anchors.left: star.right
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
                objectName: page.name + "_message"
                Layout.fillWidth: true
                Layout.leftMargin: Theme.gapSmall
                text: page.entries.message || page.countText
                color: Theme.muted
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            RowLayout {
                id: listBar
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
            visible: page.entries.row >= 0
            spacing: 0

            ElidedText {
                objectName: page.name + "_heading"
                Layout.fillWidth: true
                Layout.margins: Theme.gapLarge
                Layout.leftMargin: Theme.gapLarge + Theme.gapSmall
                Layout.bottomMargin: 0
                text: page.entries.heading
                color: Theme.muted
                font.pixelSize: Theme.noteText
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            PreviewText {
                paneName: page.name + "_source"
                heading: qsTr("Source text")
                language: page.entries.source_language
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            PreviewText {
                paneName: page.name + "_target"
                heading: qsTr("Translation result")
                language: page.entries.target_language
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
                RowLayout {
                    id: actions
                }
                ActionButton {
                    objectName: page.name + "_delete"
                    dangerous: true
                    enabled: page.entries.can_change
                    text: qsTr("Delete")
                    onClicked: page.deleteRequested()
                }
                ActionButton {
                    objectName: page.name + "_open"
                    primary: true
                    enabled: page.entries.can_change
                    text: page.width > 700 ? qsTr("Open in editors") : qsTr("Open")
                    onClicked: page.entries.open()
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
            textSize: Theme.previewText
        }
    }
}
