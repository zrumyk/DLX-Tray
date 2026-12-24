pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// Names the glossary in use, or that they are off. Without room a sign on the book tells it.
Button {
    id: button

    required property var glossaries
    // Whether the language beside it needs the room.
    property bool collapsed: false
    readonly property string situation: glossaries.state
    readonly property bool used: situation === "on" || situation === "hint"
    readonly property real nameWidth: Math.min(150, Math.ceil(name.advanceWidth) + 1)
    readonly property real fullWidth: nameWidth + 68

    implicitWidth: collapsed ? 52 : fullWidth
    implicitHeight: Theme.controlHeight
    padding: 0
    Accessible.name: qsTr("Glossaries: %1").arg(glossaries.label)
    Accessible.description: glossaries.explanation
    Keys.onReturnPressed: event => press(event)
    Keys.onEnterPressed: event => press(event)

    function press(event: var): void {
        if (event.modifiers & ~Qt.KeypadModifier)
            event.accepted = false;
        else if (!event.isAutoRepeat)
            click();
    }

    ToolTip.visible: (hovered || visualFocus) && !down
    ToolTip.delay: 600
    ToolTip.text: glossaries.label + ". " + glossaries.explanation

    TextMetrics {
        id: name
        font: title.font
        text: button.glossaries.label
    }
    contentItem: Item {
        Icon {
            id: book
            x: 11
            height: parent.height
            text: "\uE82D"
            color: button.used ? Theme.accent : Theme.muted
        }
        ThemedText {
            id: title
            visible: !button.collapsed
            x: 35
            width: button.nameWidth
            height: parent.height
            text: button.glossaries.label
            textFormat: Text.PlainText
            elide: Text.ElideRight
            color: button.used ? Theme.ink : Theme.muted
            Accessible.ignored: true
        }
        Icon {
            anchors.right: parent.right
            anchors.rightMargin: 11
            height: parent.height
            size: 10
            text: "\uE70D"
        }
        Rectangle {
            visible: button.collapsed && button.situation !== "none"
            x: 17
            y: 18
            width: 13
            height: 13
            radius: height / 2
            color: button.situation === "on" ? Theme.accent : Theme.surface
            border.width: button.situation === "on" ? 0 : 1
            border.color: button.situation === "hint" ? Theme.accent : Theme.control

            Icon {
                visible: button.situation !== "hint"
                anchors.centerIn: parent
                size: 8
                text: button.situation === "on" ? "\uE73E" : "\uE738"
                color: button.situation === "on" ? Theme.accentInk : Theme.ink
            }
            ThemedText {
                visible: button.situation === "hint"
                anchors.centerIn: parent
                text: "i"
                font.pixelSize: 10
                font.weight: Font.DemiBold
                color: Theme.accent
                Accessible.ignored: true
            }
        }
    }
    background: Rectangle {
        radius: Theme.radius
        color: button.hovered || button.down ? Theme.hover : Theme.surface
        border.width: Theme.contrast ? 1 : 0
        border.color: Theme.control

        Rectangle {
            visible: button.activeFocus && Theme.showsFocus
            anchors.fill: parent
            anchors.margins: -4
            radius: Theme.radius + 4
            color: "transparent"
            border.width: Theme.focusWidth
            border.color: Theme.ink
        }
    }
}
