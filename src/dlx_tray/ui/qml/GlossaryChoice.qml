import QtQuick
import QtQuick.Controls.Basic

// One glossary in the panel. A pair of languages has one choice, and the others are ticks.
AbstractButton {
    id: choice

    property string name
    property string details
    // Whether several of these can be chosen.
    property bool several: false
    property bool chosen: false
    // While everything is off the choice can only be read.
    property bool locked: false

    implicitHeight: 50
    enabled: !locked
    Accessible.role: several ? Accessible.CheckBox : Accessible.RadioButton
    Accessible.name: name
    Accessible.description: details
    Accessible.checkable: true
    Accessible.checked: chosen
    Keys.onReturnPressed: event => event.isAutoRepeat || click()
    Keys.onEnterPressed: event => event.isAutoRepeat || click()

    contentItem: Item {
        Rectangle {
            x: 12
            anchors.verticalCenter: parent.verticalCenter
            width: 18
            height: 18
            opacity: choice.locked ? Theme.disabledOpacity : 1
            radius: choice.several ? 5 : height / 2
            color: choice.several && choice.chosen ? Theme.accent : "transparent"
            border.width: !choice.chosen ? 1.5 : choice.several ? 0 : 5
            border.color: choice.chosen ? Theme.accent : Theme.control

            Icon {
                visible: choice.several && choice.chosen
                anchors.centerIn: parent
                size: 11
                text: "\uE73E"
                color: Theme.accentInk
            }
        }
        Column {
            x: 42
            width: parent.width - x - Theme.gap
            anchors.verticalCenter: parent.verticalCenter

            ElidedText {
                width: parent.width
                text: choice.name
                textFormat: Text.PlainText
                font.weight: Font.DemiBold
                color: choice.locked ? Theme.muted : Theme.ink
                Accessible.ignored: true
            }
            ElidedText {
                width: parent.width
                text: choice.details
                color: Theme.muted
                font.pixelSize: Theme.noteText
                Accessible.ignored: true
            }
        }
    }
    background: Rectangle {
        radius: Theme.radius
        color: choice.chosen ? (choice.locked ? Theme.sunken : Theme.accentSoft) : choice.hovered ? Theme.hover : "transparent"
        border.width: choice.chosen ? Theme.currentFrame : 0
        border.color: Theme.accent

        // Inside the frame of a chosen row, so a contrast theme shows both.
        Rectangle {
            visible: choice.activeFocus && Theme.showsFocus
            anchors.fill: parent
            anchors.margins: 2 * Theme.currentFrame
            radius: Theme.radius
            color: "transparent"
            border.width: Theme.focusWidth
            border.color: Theme.ink
        }
    }
}
