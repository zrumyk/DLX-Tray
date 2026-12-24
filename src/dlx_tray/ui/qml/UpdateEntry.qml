import QtQuick
import QtQuick.Controls.Basic

// A new version that waits for the user.
AbstractButton {
    id: entry

    property string version
    property bool collapsed: false
    readonly property bool framed: activeFocus && Theme.showsFocus
    readonly property real fullWidth: number.advanceWidth + 58
    // Never less than for a long number, so an update that appears changes nothing in the bar.
    readonly property real reservedWidth: Math.max(fullWidth, longNumber.advanceWidth + 58)

    text: qsTr("%1 available").arg(version)
    onVersionChanged: if (version && Theme.animated && Window.active) appear.restart()

    ParallelAnimation {
        id: appear

        NumberAnimation {
            target: entry
            property: "opacity"
            from: 0
            to: 1
            duration: Theme.slow
            easing.type: Easing.OutCubic
        }
        NumberAnimation {
            target: entry
            property: "scale"
            from: 0.9
            to: 1
            duration: Theme.slow
            easing.type: Easing.OutCubic
        }
    }
    implicitWidth: collapsed ? 40 : fullWidth
    implicitHeight: Theme.barHeight
    Accessible.role: Accessible.Button
    Accessible.name: text
    Keys.onReturnPressed: event => press(event)
    Keys.onEnterPressed: event => press(event)

    function press(event: var): void {
        if (event.modifiers & ~Qt.KeypadModifier)
            event.accepted = false;
        else if (!event.isAutoRepeat)
            click();
    }

    ToolTip.visible: hovered || visualFocus
    ToolTip.delay: 600
    ToolTip.text: text

    TextMetrics {
        id: number
        font.family: Theme.textFont
        font.pixelSize: Theme.bodyText
        font.weight: Font.DemiBold
        text: entry.version
    }
    TextMetrics {
        id: longNumber
        font: number.font
        text: "10.10.10"
    }
    contentItem: Item {
        Row {
            anchors.centerIn: parent
            anchors.horizontalCenterOffset: -5
            spacing: 6

            Icon {
                height: 20
                size: 14
                text: "\uE896"
                color: Theme.barMarkInk
            }
            ThemedText {
                visible: !entry.collapsed
                height: 20
                text: entry.version
                color: Theme.barMarkInk
                font.weight: Font.DemiBold
                Accessible.ignored: true
            }
        }
    }
    background: Item {
        Rectangle {
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - 10
            height: 28
            radius: height / 2
            color: Theme.barMark

            Rectangle {
                visible: entry.framed
                anchors.fill: parent
                anchors.margins: -4
                radius: height / 2
                color: "transparent"
                border.width: Theme.focusWidth
                border.color: Theme.barInk
            }
        }
    }
}
