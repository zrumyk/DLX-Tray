import QtQuick
import QtQuick.Layouts

// Says what a page is for, and offers the first step.
Rectangle {
    id: empty

    property string glyph
    property string title
    property string text
    property string note
    default property alias actions: actions.data

    radius: Theme.panelRadius
    color: Theme.surface
    border.color: Theme.line

    ColumnLayout {
        anchors.centerIn: parent
        width: Math.min(parent.width - 2 * Theme.gapHuge, 440)
        spacing: Theme.gapMedium

        Icon {
            Layout.alignment: Qt.AlignHCenter
            visible: text
            text: empty.glyph
            size: 34
            color: Theme.accent
        }
        ThemedText {
            Layout.fillWidth: true
            visible: text
            text: empty.title
            font.family: Theme.displayFont
            font.pixelSize: 20
            font.weight: Font.DemiBold
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            Accessible.role: Accessible.Heading
            Accessible.name: text
        }
        ThemedText {
            Layout.fillWidth: true
            visible: text
            text: empty.text
            color: Theme.muted
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        RowLayout {
            id: actions
            Layout.alignment: Qt.AlignHCenter
            spacing: Theme.gap
        }
        ThemedText {
            Layout.fillWidth: true
            visible: text
            text: empty.note
            color: Theme.muted
            font.pixelSize: Theme.noteText
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
    }
}
