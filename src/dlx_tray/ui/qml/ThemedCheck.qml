import QtQuick
import QtQuick.Controls.Basic

CheckBox {
    id: check

    implicitHeight: Theme.controlHeight
    padding: 0
    spacing: Theme.gap
    opacity: enabled ? 1 : Theme.disabledOpacity
    Accessible.name: text

    indicator: Rectangle {
        anchors.verticalCenter: parent.verticalCenter
        width: 20
        height: 20
        radius: Theme.gapSmall
        color: check.checked ? Theme.accent : Theme.surface
        border.width: check.checked ? 0 : 1
        border.color: Theme.control

        Icon {
            anchors.centerIn: parent
            visible: check.checked
            text: "\uE73E"
            size: 13
            color: Theme.accentInk
        }
        Rectangle {
            visible: check.activeFocus && Theme.showsFocus
            anchors.fill: parent
            anchors.margins: -3
            radius: Theme.gapSmall + 3
            color: "transparent"
            border.width: Theme.focusWidth
            border.color: Theme.ink
        }
    }
    contentItem: ThemedText {
        leftPadding: check.indicator.width + check.spacing
        text: check.text
        wrapMode: Text.Wrap
        Accessible.ignored: true
    }
}
