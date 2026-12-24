pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The glossary terms that are not in the translation. One line that opens into a list.
Rectangle {
    id: root

    required property var hint
    // Distinguishes the object names of the places that show a hint.
    property string prefix
    // How many terms the open list shows without scrolling.
    property int visibleRows: 4
    property bool open: false
    readonly property int rowHeight: Theme.controlHeight

    visible: hint.text
    implicitHeight: content.implicitHeight
    radius: Theme.radius
    color: Theme.accentSoft
    border.width: Theme.contrast ? 1 : 0
    border.color: Theme.line
    Keys.onEscapePressed: event => {
        event.accepted = open;
        open = false;
    }

    Connections {
        target: root.hint

        function onChanged(): void {
            root.open = false;
        }
    }
    ColumnLayout {
        id: content
        width: parent.width
        spacing: 0

        ColumnLayout {
            visible: root.open
            Layout.fillWidth: true
            Layout.margins: Theme.gapMedium
            Layout.bottomMargin: 0
            spacing: Theme.gapSmall

            ThemedText {
                Layout.fillWidth: true
                text: qsTr("These terms are not in the translation")
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            ListView {
                id: list
                objectName: root.prefix + "hint_list"
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(count, root.visibleRows) * root.rowHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                model: root.open ? root.hint.terms : []
                Accessible.role: Accessible.List
                Accessible.name: qsTr("These terms are not in the translation")
                ScrollBar.vertical: ScrollBar {}

                delegate: RowLayout {
                    id: term

                    required property var modelData
                    required property int index

                    width: list.width
                    height: root.rowHeight
                    spacing: Theme.gap

                    ElidedText {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        textFormat: Text.PlainText
                        text: term.modelData.source
                        color: Theme.muted
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                    ElidedText {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        textFormat: Text.PlainText
                        text: term.modelData.target
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                    ActionButton {
                        objectName: root.prefix + "hint_copy_" + term.index
                        quiet: true
                        glyph: "\uE8C8"
                        hint: qsTr("Copy %1").arg(term.modelData.target)
                        onClicked: root.hint.copy(term.index)
                        onActiveFocusChanged: if (activeFocus)
                            list.positionViewAtIndex(term.index, ListView.Contain)
                    }
                }
            }
            ThemedText {
                Layout.fillWidth: true
                text: qsTr("Check the form of the word before you use it.")
                color: Theme.muted
                font.pixelSize: Theme.noteText
                wrapMode: Text.Wrap
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: Theme.gapMedium
            Layout.rightMargin: Theme.gapSmall
            Layout.minimumHeight: Theme.controlHeight + Theme.gapSmall
            spacing: Theme.gap

            Icon {
                text: "\uE82D"
                size: 14
                color: Theme.accent
            }
            ElidedText {
                objectName: root.prefix + "hint_text"
                Layout.fillWidth: true
                textFormat: Text.StyledText
                text: root.hint.styled_text
                // The tooltip would show the markup.
                hint: truncated ? root.hint.text : ""
                font.pixelSize: Theme.noteText
                Accessible.role: Accessible.StaticText
                Accessible.name: root.hint.text
            }
            ActionButton {
                objectName: root.prefix + "hint_show"
                quiet: true
                text: root.open ? qsTr("Hide") : qsTr("Show")
                hint: qsTr("Glossary terms that are not in the translation")
                onClicked: root.open = !root.open
            }
        }
    }
}
