import QtQuick
import QtQuick.Controls.Basic

// The progress of the running operation, or a moving part while its length is unknown.
ProgressBar {
    id: bar

    required property var operations
    property string label: qsTr("Translation progress")

    objectName: "progress"
    to: Math.max(1, operations.maximum)
    value: operations.value
    indeterminate: operations.maximum === 0
    Accessible.name: label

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
                running: bar.indeterminate && bar.visible
                from: -chunk.width
                to: bar.width
                duration: 1400
                loops: Animation.Infinite
                onRunningChanged: if (!running) chunk.x = 0
            }
        }
    }
}
