pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// The standard translation or AI, for the open page. The chosen part has a tick and not only a colour.
Rectangle {
    id: root

    required property var tools
    readonly property bool ai: tools.ai_mode

    implicitWidth: parts.implicitWidth + 6
    implicitHeight: Theme.controlHeight
    radius: Theme.radius
    color: Theme.groove
    border.width: Theme.contrast ? 1 : 0
    border.color: Theme.control
    opacity: tools.can_change ? 1 : Theme.disabledOpacity
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Translation")

    component Part: AbstractButton {
        id: part

        required property bool usesAi
        property string hint
        readonly property color ink: checked && usesAi ? Theme.aiInk : Theme.ink

        implicitWidth: label.implicitWidth + (checked ? 17 : 0) + 22
        implicitHeight: root.height - 6
        checked: root.ai === usesAi
        // One stop of the Tab key, as every group of choices.
        focusPolicy: checked ? Qt.StrongFocus : Qt.ClickFocus
        Accessible.role: Accessible.RadioButton
        Accessible.name: text
        Accessible.checkable: true
        Accessible.checked: checked
        Accessible.description: hint
        onClicked: root.tools.set_ai_mode(usesAi)
        Keys.onPressed: event => {
            const target = {
                [Qt.Key_Left]: standard,
                [Qt.Key_Up]: standard,
                [Qt.Key_Right]: smart,
                [Qt.Key_Down]: smart
            }[event.key];
            if (!target || !target.enabled) {
                event.accepted = false;
                return;
            }
            target.forceActiveFocus(Qt.TabFocusReason);
            root.tools.set_ai_mode(target.usesAi);
        }
        // Ctrl+Enter translates.
        Keys.onReturnPressed: event => event.accepted = false

        ToolTip.visible: hint && hover.hovered
        ToolTip.delay: 600
        ToolTip.text: hint

        contentItem: Row {
            leftPadding: 11
            spacing: 6

            Icon {
                visible: part.checked
                height: parent.height
                size: 11
                text: "\uE73E"
                color: part.ink
            }
            ThemedText {
                id: label
                height: parent.height
                text: part.text
                color: part.ink
                font.weight: part.checked ? Font.DemiBold : Font.Normal
                Accessible.ignored: true
            }
        }
        background: Rectangle {
            radius: 6
            color: part.checked ? part.usesAi ? Theme.ai : Theme.raised : part.hovered ? Theme.hover : "transparent"
            border.width: part.checked && Theme.contrast ? 1 : 0
            border.color: Theme.control

            Rectangle {
                visible: part.activeFocus && Theme.showsFocus
                anchors.fill: parent
                anchors.margins: -5
                radius: Theme.radius + 3
                color: "transparent"
                border.width: Theme.focusWidth
                border.color: Theme.ink
            }
        }
        // A disabled control gets no hover.
        HoverHandler {
            id: hover
            parent: part.parent
            target: part
            enabled: !part.enabled
        }
    }

    Row {
        id: parts
        x: 3
        y: 3

        Part {
            id: standard
            objectName: "ai_off"
            usesAi: false
            enabled: root.tools.can_change
            text: qsTr("Standard")
        }
        Item {
            width: smart.width
            height: smart.height

            Part {
                id: smart
                objectName: "ai_on"
                usesAi: true
                enabled: root.tools.can_change && root.tools.available
                opacity: root.tools.available ? 1 : 0.7
                text: root.tools.available ? qsTr("AI") : qsTr("AI · soon")
                hint: root.tools.available ? "" : qsTr("AI is not ready for this page yet. It translates without AI for now.")
            }
        }
    }
}
