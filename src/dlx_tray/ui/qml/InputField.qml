pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

TextField {
    id: field

    readonly property bool framed: activeFocus && Theme.showsFocus

    implicitHeight: Theme.controlHeight
    leftPadding: Theme.gapMedium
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
    cursorDelegate: Caret {
        shown: field.cursorVisible
        textFont: field.font
    }

    background: Rectangle {
        radius: Theme.radius
        color: Theme.surface
        border.width: field.framed ? Theme.focusWidth : 1
        border.color: field.framed ? Theme.accent : Theme.control
    }
}
