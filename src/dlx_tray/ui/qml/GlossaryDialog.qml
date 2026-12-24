import QtQuick
import QtQuick.Layouts

// Edits the details and the terms of a glossary, or only the details of a file to import.
ModalDialog {
    id: dialog
    objectName: "glossary_dialog"

    required property var shell
    readonly property var editor: shell.glossaries_page.editor

    function save(): void {
        editor.save(name.text, description.text, source.code, target.code);
    }

    visible: editor !== null
    title: qsTr("Glossary details")
    glyph: ""
    maximumWidth: editor?.has_terms ? 860 : 580
    height: editor?.has_terms ? Math.min(600, room - 2 * Theme.gapMedium) : implicitHeight
    safeControl: name
    onEscaped: editor.cancel()
    onEditorChanged: {
        if (!editor)
            return;
        name.text = editor.name;
        description.text = editor.description;
        source.code = editor.source;
        target.code = editor.target;
    }
    // After the name got the focus.
    onOpened: if (editor?.adds) Qt.callLater(terms.add)

    GridLayout {
        columns: 4
        columnSpacing: Theme.gapMedium
        rowSpacing: Theme.gap

        ThemedText {
            text: qsTr("Name")
        }
        InputField {
            id: name
            objectName: "glossary_name"
            Layout.fillWidth: true
            Layout.columnSpan: 3
            Accessible.name: qsTr("Name")
            onAccepted: dialog.save()
        }
        ThemedText {
            text: qsTr("Languages")
        }
        OptionPicker {
            id: source
            objectName: "glossary_source"
            Layout.fillWidth: true
            Layout.preferredWidth: 1
            label: qsTr("Source language")
            model: dialog.shell.source_languages
            onChosen: chosen => code = chosen
        }
        ThemedText {
            text: "→"
            Accessible.ignored: true
        }
        OptionPicker {
            id: target
            objectName: "glossary_target"
            Layout.fillWidth: true
            Layout.preferredWidth: 1
            label: qsTr("Target language")
            model: dialog.shell.target_languages
            onChosen: chosen => code = chosen
        }
        ThemedText {
            text: qsTr("Description")
        }
        InputField {
            id: description
            objectName: "glossary_description"
            Layout.fillWidth: true
            Layout.columnSpan: 3
            Accessible.name: qsTr("Description")
            onAccepted: dialog.save()
            Keys.onTabPressed: event => {
                event.accepted = terms.visible;
                if (terms.visible)
                    terms.takeFocus();
            }
        }
    }
    TermEditor {
        id: terms
        Layout.fillWidth: true
        Layout.fillHeight: true
        visible: dialog.editor?.has_terms ?? false
        previous: description
        model: dialog.editor?.terms ?? null
    }
    ErrorText {
        objectName: "glossary_error"
        Layout.fillWidth: true
        text: dialog.editor?.error ?? ""
    }
    RowLayout {
        spacing: Theme.gap

        Item {
            Layout.fillWidth: true
        }
        ActionButton {
            objectName: "glossary_cancel"
            text: qsTr("Cancel")
            onClicked: dialog.editor.cancel()
        }
        ActionButton {
            objectName: "glossary_save"
            primary: true
            enabled: dialog.shell.glossaries_page.can_create
            text: qsTr("Save")
            onClicked: dialog.save()
        }
    }
}
