import QtQuick

// Covers one monitor with its frozen picture.
Window {
    id: root

    required property var capture
    required property int monitor
    required property string picture
    // The pointer is on this monitor, or the region was started here.
    readonly property rect area: Qt.rect(Math.min(press.startX, press.endX), Math.min(press.startY, press.endY), Math.abs(press.endX - press.startX), Math.abs(press.endY - press.startY))
    readonly property bool selecting: press.pressed && area.width > 0 && area.height > 0

    flags: Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
    title: qsTr("Screen capture")
    color: "black"
    // Alt+F4 closes the capture on every monitor.
    onClosing: close => {
        close.accepted = false;
        capture.cancel();
    }

    component Shade: Rectangle {
        color: Theme.captureShade
    }

    Image {
        anchors.fill: parent
        source: root.picture
        cache: false
    }
    Shade {
        width: parent.width
        height: root.selecting ? root.area.y : parent.height
    }
    Shade {
        visible: root.selecting
        y: root.area.bottom
        width: parent.width
        height: parent.height - y
    }
    Shade {
        visible: root.selecting
        y: root.area.y
        width: root.area.x
        height: root.area.height
    }
    Shade {
        visible: root.selecting
        x: root.area.right
        y: root.area.y
        width: parent.width - x
        height: root.area.height
    }
    Rectangle {
        visible: root.selecting
        x: root.area.x - border.width
        y: root.area.y - border.width
        width: root.area.width + 2 * border.width
        height: root.area.height + 2 * border.width
        color: "transparent"
        border.width: 2
        border.color: Theme.captureFrame
    }
    Rectangle {
        objectName: "capture_hint"
        visible: !press.pressed
        anchors.horizontalCenter: parent.horizontalCenter
        y: Theme.gapHuge
        width: Math.min(hint.implicitWidth + hint.x + Theme.gapLarge, parent.width - 2 * Theme.gapMedium)
        height: hint.height + 2 * Theme.gapMedium
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.control

        Icon {
            visible: root.capture.lost_monitor
            x: Theme.gapMedium
            height: parent.height
            text: "\uE7BA"
            color: Theme.warn
        }
        ThemedText {
            id: hint
            anchors.verticalCenter: parent.verticalCenter
            x: root.capture.lost_monitor ? 40 : Theme.gapLarge
            width: parent.width - x - Theme.gapLarge
            wrapMode: Text.Wrap
            text: root.capture.hint
            onTextChanged: hint.Accessible.announce(hint.text)
            Accessible.role: Accessible.AlertMessage
            Accessible.name: text
        }
    }
    MouseArea {
        id: press
        objectName: "capture_area"

        property real startX
        property real startY
        property real endX
        property real endY

        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        cursorShape: Qt.CrossCursor
        focus: true
        Keys.onEscapePressed: root.capture.cancel()
        Keys.onReturnPressed: root.capture.select_monitor()
        Keys.onEnterPressed: root.capture.select_monitor()
        Keys.onPressed: event => {
            // The place of the key counts, because R writes another letter in other layouts.
            if ((event.key === Qt.Key_R || event.nativeScanCode === Theme.scanCodeR) && !event.modifiers && !event.isAutoRepeat) {
                event.accepted = true;
                root.capture.select_last();
            }
        }
        onPressedChanged: root.capture.set_dragging(pressed)
        onPressed: mouse => {
            if (mouse.button === Qt.RightButton) {
                root.capture.cancel();
                return;
            }
            startX = endX = mouse.x;
            startY = endY = mouse.y;
        }
        onPositionChanged: mouse => {
            endX = Math.max(0, Math.min(width, mouse.x));
            endY = Math.max(0, Math.min(height, mouse.y));
        }
        onReleased: mouse => {
            if (mouse.button === Qt.LeftButton)
                root.capture.select(root.monitor, startX / width, startY / height, (endX - startX) / width, (endY - startY) / height);
        }
    }
}
