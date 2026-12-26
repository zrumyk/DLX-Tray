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

    readonly property var tools: shell.ai_tools
    readonly property var found: shell.text_notes
    // A narrow window has no room for a third column.
    readonly property bool beside: width >= Theme.notesBesideWidth
    readonly property bool wantsNotes: tools.ai_mode && tools.include_notes && !(shell.ai_problem.page === "text" && !shell.ai_problem.waits)
    // Beside the texts the panel stands from the start, so nothing moves when the notes come.
    readonly property bool showsNotes: found.notes.length > 0 ? found.is_saved || wantsNotes : beside && wantsNotes && !found.is_saved
    readonly property real neededHeight: panes.Layout.minimumHeight + (showsNotes && !beside ? notes.Layout.preferredHeight + spacing : 0)

    // The notes stay with their translation and can be shown again.
    function closeNotes(): void {
        if (found.is_saved)
            found.clear();
        if (tools.ai_mode && tools.include_notes)
            tools.set_include_notes(false);
    }

    spacing: Theme.gapMedium
    Component.onCompleted: takeFocus()

    GridLayout {
        columns: page.beside ? 2 : 1
        columnSpacing: Theme.gapMedium
        rowSpacing: Theme.gapMedium

        TextPanes {
            id: panes
            // With the notes below, both have to fit into the smallest window.
            Layout.minimumHeight: page.showsNotes && !page.beside ? 225 : 260
            Layout.fillWidth: true
            Layout.fillHeight: true
            shell: page.shell
            active: translation.shows_text
            showsNotes: page.showsNotes
            onGlossariesRequested: page.glossariesRequested()
            onCopyRequested: page.shell.copy_result()
            onInspected: (position, inSource) => page.shell.text_notes.inspect(position, inSource)
        }
        NotesPanel {
            id: notes
            visible: page.showsNotes
            Layout.fillWidth: !page.beside
            Layout.fillHeight: page.beside
            beside: page.beside
            // The texts keep room for their buttons.
            largestWidth: Math.max(200, page.width - 2 * Theme.leastSheetWidth - Theme.sheetGap - Theme.gapMedium)
            Layout.preferredWidth: Math.min(chosenWidth, largestWidth)
            Layout.preferredHeight: 102
            notes: page.found.notes
            chosen: page.found.chosen
            closes: page.found.is_saved || page.tools.can_change
            placeholder: page.found.is_shown ? qsTr("This translation has no notes.") : qsTr("Explanations of the translation will be here: idioms, alternatives, grammar.")
            onPicked: index => page.found.choose(index)
            onClosed: {
                page.closeNotes();
                page.takeFocus();
            }
        }
    }
}
