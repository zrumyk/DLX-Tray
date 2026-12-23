import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: page

    required property var shell

    spacing: Theme.gapMedium
    Component.onCompleted: panes.takeFocus()

    TextPanes {
        id: panes
        Layout.fillWidth: true
        Layout.fillHeight: true
        shell: page.shell
        active: !translation.in_file
        onCopyRequested: page.shell.copy_result()
    }
    ProgressRow {
        Layout.fillWidth: true
        operations: page.shell.operations_controller
    }
}
