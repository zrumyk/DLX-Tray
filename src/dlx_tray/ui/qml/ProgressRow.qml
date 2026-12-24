import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// A line over the whole width, with the text and Cancel below it.
ColumnLayout {
    id: row

    required property var operations

    visible: operations.is_busy
    spacing: Theme.gap

    ProgressBar {
        id: bar
        objectName: "progress"
        Layout.fillWidth: true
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
    RowLayout {
        spacing: Theme.gap

        ThemedText {
            objectName: "progress_text"
            Layout.fillWidth: true
            Layout.minimumHeight: Theme.controlHeight
            text: row.operations.text
            color: Theme.muted
            font.pixelSize: Theme.noteText
            wrapMode: Text.Wrap
            maximumLineCount: 3
            elide: Text.ElideRight
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        ActionButton {
            objectName: "cancel"
            visible: row.operations.cancellable
            enabled: row.operations.can_cancel
            quiet: true
            raised: true
            text: qsTr("Cancel")
            onClicked: row.operations.cancel()
        }
    }
}
