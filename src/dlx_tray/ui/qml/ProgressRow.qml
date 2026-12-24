import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

RowLayout {
    id: row

    required property var operations

    visible: operations.is_busy
    spacing: Theme.gapMedium

    ElidedText {
        objectName: "progress_text"
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        text: row.operations.text
    }
    ProgressBar {
        id: bar
        objectName: "progress"
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        to: Math.max(1, row.operations.maximum)
        value: row.operations.value
        indeterminate: row.operations.maximum === 0
        Accessible.name: qsTr("Translation progress")

        background: Rectangle {
            implicitHeight: 4
            radius: 2
            color: Theme.surface
            border.width: Theme.contrast ? 1 : 0
            border.color: Theme.line
        }
        contentItem: Item {
            clip: true

            Rectangle {
                id: chunk
                width: bar.indeterminate ? parent.width / 4 : parent.width * bar.position
                height: parent.height
                radius: 2
                color: Theme.accent

                XAnimator on x {
                    running: bar.indeterminate && row.visible
                    from: -chunk.width
                    to: bar.width
                    duration: 1400
                    loops: Animation.Infinite
                    onRunningChanged: if (!running) chunk.x = 0
                }
            }
        }
    }
    ActionButton {
        objectName: "cancel"
        visible: row.operations.cancellable
        enabled: row.operations.can_cancel
        text: qsTr("Cancel")
        onClicked: row.operations.cancel()
    }
}
