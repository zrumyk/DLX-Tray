import QtQuick

// Explains a problem on a page. The title can be left out.
Rectangle {
    id: note

    property string title
    property string text

    implicitHeight: words.height + 2 * Theme.gapMedium
    radius: Theme.radius
    color: Theme.warnSoft
    border.width: Theme.contrast ? 1 : 0
    border.color: Theme.warn

    Icon {
        x: Theme.gapMedium
        y: Theme.gapMedium
        height: 20
        text: "\uE7BA"
        color: Theme.warn
    }
    Column {
        id: words
        x: 40
        y: Theme.gapMedium
        width: parent.width - x - Theme.gapMedium
        spacing: Theme.gapSmall

        ThemedText {
            visible: text
            width: parent.width
            wrapMode: Text.Wrap
            font.weight: Font.DemiBold
            text: note.title
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        ThemedText {
            width: parent.width
            wrapMode: Text.Wrap
            text: note.text
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
    }
}
