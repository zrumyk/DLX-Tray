import QtQuick
import QtQuick.Controls.Basic

// The progress of the running operation, or a moving part while its length is unknown.
ProgressBar {
    id: bar

    required property var operations
    property bool ai: false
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
            readonly property real still: bar.indeterminate ? (parent.width - width) / 2 : 0
            onStillChanged: if (!waiting.running) x = still
            width: bar.indeterminate ? parent.width / 4 : parent.width * bar.position
            height: parent.height
            radius: 2
            color: bar.ai ? Theme.ai : Theme.accent

            // Without animations the part stands in the middle, and the text beside it tells the rest.
            SequentialAnimation {
                id: waiting
                running: bar.indeterminate && bar.visible && Theme.animated
                loops: Animation.Infinite
                onRunningChanged: if (!running) chunk.x = chunk.still

                XAnimator {
                    target: chunk
                    from: 0
                    to: bar.width - chunk.width
                    duration: 700
                    easing.type: Easing.InOutSine
                }
                XAnimator {
                    target: chunk
                    from: bar.width - chunk.width
                    to: 0
                    duration: 700
                    easing.type: Easing.InOutSine
                }
            }
        }
    }
}
