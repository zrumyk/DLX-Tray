import QtQuick
import QtQuick.Controls.Basic

// A small picture of a theme.
RadioButton {
    id: choice

    property color sample
    property color secondSample: sample
    readonly property bool framed: activeFocus && Theme.showsFocus

    implicitWidth: 120
    implicitHeight: 84
    padding: 0
    indicator: null
    opacity: enabled ? 1 : Theme.disabledOpacity
    Accessible.name: text

    background: Rectangle {
        height: 60
        radius: Theme.radius
        color: choice.sample
        border.width: choice.checked || choice.framed ? Theme.focusWidth : 1
        border.color: choice.framed ? Theme.ink : choice.checked ? Theme.accent : Theme.control

        Rectangle {
            x: parent.width / 2
            y: Theme.focusWidth
            width: parent.width / 2 - Theme.focusWidth
            height: parent.height - 2 * Theme.focusWidth
            topRightRadius: Theme.gapSmall
            bottomRightRadius: Theme.gapSmall
            color: choice.secondSample
        }
        Rectangle {
            x: Theme.gapMedium
            y: 14
            width: 74
            height: 6
            radius: 3
            color: Theme.sampleText
        }
        Rectangle {
            x: Theme.gapMedium
            y: 28
            width: 50
            height: 6
            radius: 3
            color: Theme.sampleAccent
        }
    }
    contentItem: Item {
        Row {
            y: 64
            spacing: Theme.gapSmall

            Icon {
                visible: choice.checked
                height: caption.height
                text: "\uE73E"
                size: 12
                color: Theme.accent
            }
            ThemedText {
                id: caption
                text: choice.text
                font.pixelSize: Theme.noteText
                font.weight: choice.checked ? Font.DemiBold : Font.Normal
                Accessible.ignored: true
            }
        }
    }
}
