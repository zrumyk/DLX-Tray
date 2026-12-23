import QtQuick
import QtQuick.Controls.Basic

TextField {
    id: field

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
    onPressed: focusReason = Qt.MouseFocusReason

    readonly property ClickFocus click: ClickFocus {
        active: field.activeFocus
        reason: field.focusReason
    }

    background: Rectangle {
        radius: Theme.radius
        color: Theme.surface
        border.width: field.click.framed ? Theme.focusWidth : 1
        border.color: field.click.framed ? Theme.accent : Theme.control
    }
}
