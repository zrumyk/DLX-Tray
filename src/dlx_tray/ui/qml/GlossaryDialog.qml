import QtQuick
import QtQuick.Layouts

// Edits the details and the terms of a glossary, or only the details of a file to import.
ModalDialog {
    id: dialog

    required property var shell
    readonly property var editor: shell.glossaries_page.editor

    function save(): void {
        editor.save(name.text, description.text, source.code, target.code);
    }

    visible: editor !== null
    title: qsTr("Glossary details")
    glyph: ""
    maximumWidth: editor?.has_terms ? 860 : 580
    height: editor?.has_terms ? Math.min(600, parent.height - 2 * Theme.gapHuge) : implicitHeight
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
        LanguagePicker {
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
        LanguagePicker {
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
                    terms.focusCell(0, -1);
            }
        }
    }
    TermList {
        id: terms
        Layout.fillWidth: true
        Layout.fillHeight: true
        visible: dialog.editor?.has_terms ?? false
        prefix: "edit_"
        previous: description
        next: addButton
        editable: true
        model: dialog.editor?.terms ?? null
    }
    RowLayout {
        visible: terms.visible
        spacing: Theme.gap

        ActionButton {
            id: addButton
            objectName: "add_term"
            glyph: "\uE710"
            text: qsTr("Add term")
            onClicked: terms.add()
            Keys.onBacktabPressed: terms.focusCell(terms.count - 1, terms.lastColumn)
        }
        ActionButton {
            objectName: "remove_terms"
            dangerous: true
            enabled: terms.model?.has_chosen ?? false
            text: qsTr("Remove selected terms")
            onClicked: terms.model.remove_chosen()
        }
    }
    ThemedText {
        objectName: "glossary_error"
        Layout.fillWidth: true
        visible: text
        text: dialog.editor?.error ?? ""
        color: Theme.danger
        wrapMode: Text.Wrap
        Accessible.role: Accessible.AlertMessage
        Accessible.name: text
        onVisibleChanged: if (visible) Accessible.announce(text, Accessible.Assertive)
    }
    RowLayout {
        spacing: Theme.gap

        Item {
            Layout.fillWidth: true
        }
        ActionButton {
            objectName: "glossary_save"
            primary: true
            enabled: dialog.shell.glossaries_page.can_create
            text: qsTr("Save")
            onClicked: dialog.save()
        }
        ActionButton {
            objectName: "glossary_cancel"
            text: qsTr("Cancel")
            onClicked: dialog.editor.cancel()
        }
    }
}
