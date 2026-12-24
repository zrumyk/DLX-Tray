import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: page

    required property var shell

    signal glossariesRequested

    function takeFocus(): void {
        panes.takeFocus();
    }
    function focusTranslate(): void {
        panes.focusTranslate();
    }

    readonly property real neededHeight: panes.Layout.minimumHeight + (notes.visible && width < Theme.notesBesideWidth ? notes.Layout.preferredHeight + spacing : 0)

    spacing: Theme.gapMedium
    Component.onCompleted: takeFocus()

    GridLayout {
        // A narrow window has no room for a third column.
        columns: page.width < Theme.notesBesideWidth ? 1 : 2
        columnSpacing: Theme.gapMedium
        rowSpacing: Theme.gapMedium

        TextPanes {
            id: panes
            Layout.minimumHeight: 260
            Layout.fillWidth: true
            Layout.fillHeight: true
            shell: page.shell
            active: !translation.in_file
            automatic: page.shell.automatic_translation
            savable: true
            termHint: page.shell.text_hint
            termChanges: page.shell.term_changes
            onGlossariesRequested: page.glossariesRequested()
            onCopyRequested: page.shell.copy_result()
            onInspected: (position, inSource) => page.shell.text_notes.inspect(position, inSource)
        }
        NotesPanel {
            id: notes
            Layout.fillWidth: page.width < Theme.notesBesideWidth
            Layout.fillHeight: page.width >= Theme.notesBesideWidth
            beside: page.width >= Theme.notesBesideWidth
            // The texts keep room for their buttons.
            largestWidth: Math.max(200, page.width - 2 * Theme.leastSheetWidth - Theme.sheetGap - Theme.gapMedium)
            Layout.preferredWidth: Math.min(chosenWidth, largestWidth)
            Layout.preferredHeight: 150
            controller: page.shell.text_notes
            tools: page.shell.ai_tools
        }
    }
}
