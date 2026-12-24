import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: page

    required property var shell

    function takeFocus(): void {
        panes.takeFocus();
    }
    function focusTranslate(): void {
        panes.focusTranslate();
    }

    readonly property real neededHeight: panes.Layout.minimumHeight + (notes.visible && width < 800 ? notes.Layout.preferredHeight + spacing : 0) + Theme.controlHeight + (typing.narrow ? Theme.gapHuge : 0) + spacing

    spacing: Theme.gapMedium
    Component.onCompleted: takeFocus()

    GridLayout {
        // A narrow window has no room for a third column.
        columns: page.width < 800 ? 1 : 2
        columnSpacing: Theme.gapMedium
        rowSpacing: Theme.gapMedium

        TextPanes {
            id: panes
            Layout.minimumHeight: 180
            Layout.fillWidth: true
            Layout.fillHeight: true
            shell: page.shell
            active: !translation.in_file
            outdated: page.shell.automatic_translation.outdated
            savable: true
            termHint: page.shell.text_hint
            onCopyRequested: page.shell.copy_result()
            onInspected: (position, inSource) => page.shell.text_notes.inspect(position, inSource)
        }
        NotesPanel {
            id: notes
            Layout.fillWidth: page.width < 800
            Layout.fillHeight: page.width >= 800
            beside: page.width >= 800
            // The texts keep room for their buttons.
            largestWidth: Math.max(260, page.width - 540)
            Layout.preferredWidth: Math.min(chosenWidth, largestWidth)
            Layout.preferredHeight: 150
            controller: page.shell.text_notes
            tools: page.shell.ai_tools
        }
    }
    TypingRow {
        id: typing
        Layout.fillWidth: true
        visible: !progress.visible
        narrow: page.width < 660
        automatic: page.shell.automatic_translation
    }
    ProgressRow {
        id: progress
        Layout.fillWidth: true
        operations: page.shell.operations_controller
    }
}
