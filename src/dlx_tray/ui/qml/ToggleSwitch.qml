import QtQuick
import QtQuick.Controls.Basic

// The place of the knob and the tick show the state, not only the colour.
Switch {
    id: toggle

    property color accent: Theme.accent
    property color accentInk: Theme.accentInk

    implicitHeight: Theme.controlHeight
    padding: 0
    spacing: 10
    opacity: enabled ? 1 : Theme.disabledOpacity
    Accessible.name: text

    indicator: Rectangle {
        anchors.verticalCenter: parent.verticalCenter
        width: 40
        height: 22
        radius: height / 2
        color: toggle.checked ? toggle.accent : "transparent"
        border.width: toggle.checked ? 0 : 1.5
        border.color: Theme.control

        Rectangle {
            x: toggle.checked ? parent.width - width - 3 : 4
            Behavior on x {
                // Not when a page or a list first shows it.
                enabled: toggle.hovered || toggle.pressed || toggle.activeFocus
                NumberAnimation {
                    duration: Theme.quick
                    easing.type: Easing.OutCubic
                }
            }
            anchors.verticalCenter: parent.verticalCenter
            width: toggle.checked ? 16 : 13
            height: width
            radius: width / 2
            color: toggle.checked ? toggle.accentInk : Theme.control

            Icon {
                anchors.centerIn: parent
                visible: toggle.checked
                text: "\uE73E"
                size: 10
                color: toggle.accent
            }
        }
        Rectangle {
            visible: toggle.activeFocus && Theme.showsFocus
            anchors.fill: parent
            anchors.margins: -4
            radius: height / 2
            color: "transparent"
            border.width: Theme.focusWidth
            border.color: Theme.ink
        }
    }
    contentItem: ThemedText {
        leftPadding: toggle.indicator.width + toggle.spacing
        text: toggle.text
        font.pixelSize: Theme.noteText
        lineHeight: 0.95
        wrapMode: Text.Wrap
        maximumLineCount: 2
        Accessible.ignored: true
    }
}
