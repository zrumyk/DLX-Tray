import QtQuick
import QtQuick.Layouts

// A line over the whole width, with the text and Cancel below it.
ColumnLayout {
    id: row

    required property var operations

    visible: operations.is_busy
    spacing: Theme.gap

    ProgressLine {
        Layout.fillWidth: true
        operations: row.operations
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
