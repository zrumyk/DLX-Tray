import QtQuick
import QtQuick.Controls.Basic

AbstractButton {
    id: button

    property string glyph
    property string badge
    property bool collapsed: false
    readonly property bool framed: activeFocus && Theme.showsFocus
    // Something new that waits for the user.
    property bool highlighted: false

    implicitWidth: collapsed ? Theme.railCollapsedWidth : Theme.railWidth
    implicitHeight: Theme.railItemHeight
    Accessible.role: Accessible.PageTab
    Accessible.name: badge ? text + ", " + badge : text
    Accessible.selected: checked
    Keys.onReturnPressed: event => press(event)
    Keys.onEnterPressed: event => press(event)

    function press(event: var): void {
        if (!event.isAutoRepeat)
            click();
    }

    ToolTip.visible: collapsed && (hovered || visualFocus)
    ToolTip.delay: 600
    ToolTip.text: Accessible.name

    contentItem: Item {
        Icon {
            x: 13
            width: 18
            height: parent.height
            text: button.glyph
            color: !button.enabled ? Theme.muted : button.checked || button.highlighted ? Theme.accent : Theme.ink
        }
        ThemedText {
            visible: !button.collapsed
            x: 44
            height: parent.height
            text: button.text
            color: !button.enabled ? Theme.muted : button.highlighted ? Theme.accent : Theme.ink
            font.weight: button.checked || button.highlighted ? Font.DemiBold : Font.Normal
            Accessible.ignored: true
        }
        Rectangle {
            visible: button.badge && !button.collapsed
            anchors.right: parent.right
            anchors.rightMargin: 10
            anchors.verticalCenter: parent.verticalCenter
            width: badgeText.implicitWidth + 14
            height: 20
            radius: height / 2
            color: "transparent"
            border.color: Theme.control

            ThemedText {
                id: badgeText
                anchors.centerIn: parent
                text: button.badge
                color: Theme.muted
                font.pixelSize: Theme.smallText
                Accessible.ignored: true
            }
        }
    }
    background: Rectangle {
        radius: Theme.radius
        color: button.checked ? Theme.accentSoft : button.hovered && button.enabled ? Theme.hover : "transparent"
        border.width: button.framed ? Theme.focusWidth : button.highlighted ? 1 : 0
        border.color: button.framed ? Theme.ink : Theme.accent

        Rectangle {
            visible: button.checked
            anchors.verticalCenter: parent.verticalCenter
            width: 3
            height: 18
            radius: 2
            color: Theme.accent
        }
    }
}
