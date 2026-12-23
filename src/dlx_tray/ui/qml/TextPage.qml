import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: page

    required property var shell

    function takeFocus(): void {
        panes.takeFocus();
    }

    spacing: Theme.gapMedium
    Component.onCompleted: takeFocus()

    GridLayout {
        // A narrow window has no room for a third column.
        columns: page.width < 800 ? 1 : 2
        columnSpacing: Theme.gapMedium
        rowSpacing: Theme.gapMedium

        TextPanes {
            id: panes
            Layout.fillWidth: true
            Layout.fillHeight: true
            shell: page.shell
            active: !translation.in_file
            onCopyRequested: page.shell.copy_result()
            onInspected: (position, inSource) => page.shell.inspect(position, inSource)
        }
        NotesPanel {
            Layout.fillWidth: page.width < 800
            Layout.fillHeight: page.width >= 800
            Layout.preferredWidth: 260
            Layout.preferredHeight: 150
            visible: page.shell.notes_text
            text: page.shell.notes_text
        }
    }
    ProgressRow {
        Layout.fillWidth: true
        operations: page.shell.operations_controller
    }
}
