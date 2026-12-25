import QtQuick

// The kind of a file in a list, in letters and in the colours of its drawing.
Rectangle {
    id: badge

    property string kind

    implicitWidth: 40
    implicitHeight: 36
    radius: 6
    color: Theme.fileGrounds[kind] ?? Theme.sunken
    border.width: Theme.contrast ? 1 : 0
    border.color: Theme.line

    ThemedText {
        anchors.centerIn: parent
        text: badge.kind.toUpperCase()
        color: Theme.fileInks[badge.kind] ?? Theme.ink
        font.pixelSize: 11
        font.weight: Font.Bold
        Accessible.ignored: true
    }
}
