pragma ComponentBehavior: Bound
import QtQuick

// A file as a thing: its drawing, its name and one line about it.
Rectangle {
    id: card

    property string kind
    property alias name: title.text
    property alias line: note.text
    property alias lineColor: note.color
    // How much of the drawing is filled, from 0 to 1.
    property real filled: 1
    property bool translated: false
    // The height for the drawing here and beside it. Both drawings have the same size.
    readonly property real room: height - words.height - 48
    property real otherRoom: Infinity
    // Only the place where a file will be.
    property bool vague: false
    // Distinguishes the object names of the two files.
    property string prefix

    // Another file of the same kind keeps its drawing, so its name starts the animation.
    onNameChanged: if (name && art.item) present()

    function present(): void {
        if (Theme.animated && visible)
            appear.restart();
    }

    radius: 10
    color: vague ? "transparent" : Theme.fileGrounds[kind] ?? Theme.sunken
    border.width: Theme.contrast || vague ? 1 : 0
    border.color: vague ? Theme.control : Theme.line

    // A start without a file does not need its many shapes.
    Loader {
        id: art
        active: card.kind
        visible: height >= 40
        x: Theme.gapHuge
        // Both drawings also begin at the same height.
        y: Theme.gapLarge + Math.max(0, Math.min(card.room, card.otherRoom) - height) / 2
        width: parent.width - 2 * x
        height: Math.min(card.room, card.otherRoom, 300)
        onLoaded: card.present()

        ParallelAnimation {
            id: appear

            NumberAnimation {
                target: art
                property: "opacity"
                from: 0
                to: 1
                duration: Theme.slow
                easing.type: Easing.OutCubic
            }
            NumberAnimation {
                target: art
                property: "scale"
                from: 0.94
                to: 1
                duration: Theme.slow
                easing.type: Easing.OutCubic
            }
        }
        sourceComponent: FileArt {
            kind: card.kind
            filled: card.filled
            translated: card.translated
        }
    }
    Column {
        id: words
        x: Theme.gapLarge
        width: parent.width - 2 * x
        anchors.bottom: parent.bottom
        anchors.bottomMargin: Theme.gapLarge
        spacing: 2

        ElidedText {
            id: title
            objectName: card.prefix + "name"
            visible: text
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideMiddle
            textFormat: Text.PlainText
            font.pixelSize: 16
            font.weight: Font.DemiBold
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        ThemedText {
            id: note
            objectName: card.prefix + "line"
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            color: Theme.muted
            font.pixelSize: Theme.noteText
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
    }
}
