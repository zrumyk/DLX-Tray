pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The terms and the brief that Cloud AI found, before the translation uses them.
ModalDialog {
    id: dialog

    required property var shell
    readonly property var review: shell.term_review

    visible: review !== null && !review.saving
    title: qsTr("Review document terms")
    glyph: ""
    maximumWidth: 900
    height: Math.min(640, room - 2 * Theme.gapMedium)
    safeControl: brief
    onEscaped: review.cancel()
    onReviewChanged: if (review) brief.text = review.brief

    ThemedText {
        text: qsTr("Document brief")
        Accessible.ignored: true
    }
    ScrollView {
        Layout.fillWidth: true
        Layout.preferredHeight: 84
        contentWidth: availableWidth

        TextArea {
            id: brief
            objectName: "review_brief"
            padding: Theme.gap
            wrapMode: TextEdit.Wrap
            textFormat: TextEdit.PlainText
            selectByMouse: true
            color: Theme.ink
            selectionColor: Theme.accent
            selectedTextColor: Theme.accentInk
            font.family: Theme.textFont
            font.pixelSize: Theme.bodyText
            cursorDelegate: Caret {
                shown: brief.cursorVisible
                textFont: brief.font
            }
            Accessible.name: qsTr("Document brief")
            Keys.onTabPressed: terms.takeFocus()
            Keys.onBacktabPressed: lastButton.forceActiveFocus(Qt.BacktabFocusReason)
        }
        background: Rectangle {
            radius: Theme.radius
            color: Theme.surface
            border.width: brief.activeFocus && Theme.showsFocus ? Theme.focusWidth : 1
            border.color: brief.activeFocus && Theme.showsFocus ? Theme.accent : Theme.control
        }
    }
    ThemedText {
        objectName: "review_empty"
        Layout.fillWidth: true
        visible: !(dialog.review?.has_candidates ?? true)
        text: qsTr("No document terms were found. You can add your own.")
        color: Theme.muted
        wrapMode: Text.Wrap
    }
    TermEditor {
        id: terms
        Layout.fillWidth: true
        Layout.fillHeight: true
        candidates: dialog.review?.has_candidates ?? false
        previous: brief
        model: dialog.review?.terms ?? null
    }
    ErrorText {
        objectName: "review_error"
        Layout.fillWidth: true
        text: dialog.review?.error ?? ""
    }
    RowLayout {
        spacing: Theme.gap

        ActionButton {
            objectName: "review_save"
            enabled: (terms.model?.count ?? 0) > 0
            text: qsTr("Save to glossary…")
            onClicked: dialog.review.start_saving()
        }
        Item {
            Layout.fillWidth: true
        }
        ActionButton {
            id: cancel
            objectName: "review_cancel"
            text: qsTr("Cancel")
            onClicked: dialog.review.cancel()
        }
        ActionButton {
            id: lastButton
            objectName: "review_translate"
            primary: true
            text: qsTr("Translate")
            onClicked: dialog.review.translate(brief.text)
        }
    }
}
