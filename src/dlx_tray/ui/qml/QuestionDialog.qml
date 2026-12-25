import QtQuick
import QtQuick.Layouts

// Asks a question from the shell. Enter does what loses nothing: it cancels, saves or accepts an option.
ModalDialog {
    id: dialog

    required property var shell
    readonly property var question: shell.question

    function answer(accepted: bool): void {
        shell.answer_question(accepted, option.checked);
    }

    visible: question.title !== undefined
    title: question.title ?? ""
    message: question.text ?? ""
    safeControl: question.save ? save : question.option ? accept : cancel
    onAboutToShow: option.checked = false
    onEscaped: answer(false)

    ThemedText {
        objectName: "question_text"
        Layout.fillWidth: true
        text: dialog.message
        wrapMode: Text.Wrap
    }
    ThemedCheck {
        id: option
        objectName: "question_option"
        Layout.fillWidth: true
        visible: text
        text: dialog.question.option ?? ""
    }
    RowLayout {
        Layout.topMargin: Theme.gapSmall
        spacing: Theme.gap

        Item {
            Layout.fillWidth: true
        }
        ActionButton {
            id: cancel
            objectName: "question_cancel"
            text: dialog.question.save ? qsTr("Go back") : qsTr("Cancel")
            onClicked: dialog.answer(false)
        }
        ActionButton {
            id: accept
            objectName: "question_accept"
            // Every question without an option would lose something.
            dangerous: !dialog.question.option
            primary: !dangerous
            text: dialog.question.accept ?? ""
            onClicked: dialog.answer(true)
        }
        ActionButton {
            id: save
            objectName: "question_save"
            visible: text
            primary: true
            text: dialog.question.save ?? ""
            onClicked: dialog.shell.save_from_question()
        }
    }
}
