import QtQuick
import QtQuick.Layouts

// Puts the reviewed terms into a new or a saved glossary, then returns to the review.
ModalDialog {
    id: dialog

    required property var shell
    readonly property var review: shell.term_review
    readonly property var glossaries: review?.glossaries ?? []

    visible: review?.saving ?? false
    title: qsTr("Save reviewed terms")
    glyph: ""
    safeControl: create
    onEscaped: review.stop_saving()
    // The list arrives after the dialog has opened.
    onGlossariesChanged: {
        if (!glossaries.some(glossary => glossary.code === saved.code))
            saved.code = glossaries.length > 0 ? glossaries[0].code : "";
    }

    ActionButton {
        id: create
        objectName: "terms_new"
        enabled: dialog.review?.can_save ?? false
        text: qsTr("Save as new glossary…")
        onClicked: dialog.review.save_as_new()
    }
    ThemedText {
        Layout.fillWidth: true
        visible: dialog.glossaries.length > 0
        text: qsTr("Reviewed equivalents replace matching saved terms.")
        color: Theme.muted
        wrapMode: Text.Wrap
    }
    RowLayout {
        visible: dialog.glossaries.length > 0
        spacing: Theme.gap

        OptionPicker {
            id: saved
            objectName: "terms_glossary"
            Layout.fillWidth: true
            enabled: dialog.review?.can_save ?? false
            label: qsTr("Saved glossaries")
            model: dialog.glossaries
            onChosen: chosen => code = chosen
            // A new list resets the shown row.
            onModelChanged: currentIndex = indexOfValue(code)
        }
        ActionButton {
            objectName: "terms_merge"
            enabled: saved.enabled
            text: qsTr("Merge reviewed terms")
            onClicked: dialog.review.merge(saved.code)
        }
    }
    ErrorText {
        objectName: "terms_error"
        Layout.fillWidth: true
        text: dialog.review?.error ?? ""
    }
    RowLayout {
        Item {
            Layout.fillWidth: true
        }
        ActionButton {
            objectName: "terms_cancel"
            enabled: dialog.review?.can_save ?? false
            text: qsTr("Cancel")
            onClicked: dialog.review.stop_saving()
        }
    }
}
