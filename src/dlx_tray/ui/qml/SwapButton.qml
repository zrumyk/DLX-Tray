import QtQuick

// Lies on the seam of the two sheets.
ActionButton {
    id: swap

    implicitWidth: 38
    implicitHeight: 38
    glyph: "\uE8AB"
    glyphColor: enabled ? Theme.accent : Theme.muted
    opacity: 1

    background: Rectangle {
        radius: width / 2
        color: swap.enabled && (swap.hovered || swap.down) ? Theme.hover : Theme.surface
        border.color: Theme.control

        Rectangle {
            visible: swap.activeFocus && Theme.showsFocus
            anchors.fill: parent
            anchors.margins: -4
            radius: width / 2
            color: "transparent"
            border.width: Theme.focusWidth
            border.color: Theme.ink
        }
    }
}
