import QtQuick
import QtQuick.Controls.Basic

MenuItem {
    id: item

    // An item that never applies takes no space.
    property bool available: true

    visible: available
    implicitHeight: available ? 32 : 0
    height: implicitHeight
    opacity: enabled ? 1 : Theme.disabledOpacity

    contentItem: ThemedText {
        leftPadding: Theme.gap
        text: item.text
        Accessible.ignored: true
    }
    background: Rectangle {
        radius: Theme.gapSmall
        color: item.highlighted ? Theme.accentSoft : "transparent"
        border.width: item.highlighted ? Theme.currentFrame : 0
        border.color: Theme.ink
    }
}
