import QtQuick
import QtQuick.Layouts

// One line on the sheet of a translation, with a button if there is something to do.
Rectangle {
    id: note

    property string glyph
    property string text
    property bool warns: false
    property alias action: button.text
    property alias actionName: button.objectName
    property alias actionEnabled: button.enabled

    signal triggered

    implicitHeight: Math.max(44, words.implicitHeight + 2 * Theme.gap)
    radius: Theme.radius
    color: warns ? Theme.warnSoft : Theme.surface
    border.width: Theme.contrast ? 1 : 0
    border.color: warns ? Theme.warn : Theme.line

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 14
        anchors.rightMargin: 5
        spacing: Theme.gap

        Icon {
            size: 14
            text: note.glyph
            color: note.warns ? Theme.warn : Theme.accent
        }
        ThemedText {
            id: words
            Layout.fillWidth: true
            text: note.text
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            font.pixelSize: Theme.noteText
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        ActionButton {
            id: button
            visible: text
            quiet: true
            onClicked: note.triggered()
        }
    }
}
