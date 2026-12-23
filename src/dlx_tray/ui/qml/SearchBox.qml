import QtQuick
import QtQuick.Controls.Basic

TextField {
    id: field

    implicitHeight: Theme.controlHeight
    leftPadding: Theme.controlHeight
    rightPadding: Theme.gapMedium
    verticalAlignment: TextInput.AlignVCenter
    selectByMouse: true
    opacity: enabled ? 1 : Theme.disabledOpacity
    color: Theme.ink
    placeholderTextColor: Theme.muted
    selectionColor: Theme.accent
    selectedTextColor: Theme.accentInk
    font.family: Theme.textFont
    font.pixelSize: Theme.bodyText
    Keys.onEscapePressed: event => text ? clear() : event.accepted = false

    background: Rectangle {
        radius: Theme.radius
        color: Theme.surface
        border.width: field.activeFocus ? Theme.focusWidth : 1
        border.color: field.activeFocus ? Theme.accent : Theme.control

        Icon {
            x: 10
            height: parent.height
            text: "\uE721"
            color: Theme.muted
        }
    }
}
