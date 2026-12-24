import QtQuick
import QtQuick.Layouts

// A table of terms with buttons that add and remove rows.
ColumnLayout {
    id: editor

    required property var model
    property bool candidates: false
    // The control before the table.
    property Item previous

    function add(): void {
        terms.add();
    }
    function takeFocus(): void {
        terms.focusCell(0, -1);
    }

    spacing: Theme.gapMedium

    TermList {
        id: terms
        Layout.fillWidth: true
        Layout.fillHeight: true
        prefix: "edit_"
        previous: editor.previous
        next: addButton
        editable: true
        candidates: editor.candidates
        model: editor.model
    }
    RowLayout {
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
}
