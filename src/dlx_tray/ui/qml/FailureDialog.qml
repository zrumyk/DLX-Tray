import QtQuick
import QtQuick.Layouts

// Asks what to do with a part of the text that could not be translated.
ModalDialog {
    id: dialog

    required property var shell
    readonly property var failure: shell.failure

    function answer(action: string): void {
        shell.answer_failure(action);
    }

    visible: failure.heading !== undefined
    title: qsTr("Translation paused")
    message: visible ? failure.heading + " " + failure.reason : ""
    safeControl: cancel
    onEscaped: answer("cancel")

    ThemedText {
        id: heading
        objectName: "failure_heading"
        Layout.fillWidth: true
        text: dialog.failure.heading ?? ""
        wrapMode: Text.Wrap
    }
    ThemedText {
        id: reason
        objectName: "failure_reason"
        Layout.fillWidth: true
        text: dialog.failure.reason ?? ""
        font.weight: Font.DemiBold
        wrapMode: Text.Wrap
    }
    ThemedText {
        objectName: "failure_choices"
        Layout.fillWidth: true
        text: dialog.failure.choices ?? ""
        color: Theme.muted
        wrapMode: Text.Wrap
    }
    ThemedText {
        id: feedback
        objectName: "failure_feedback"
        Layout.fillWidth: true
        visible: text
        text: dialog.shell.diagnostics_message
        wrapMode: Text.Wrap
        Accessible.role: Accessible.AlertMessage
    }
    RowLayout {
        Layout.fillWidth: true
        Layout.topMargin: Theme.gapSmall
        spacing: Theme.gap

        ActionButton {
            objectName: "failure_diagnostics"
            quiet: true
            text: qsTr("Copy diagnostics")
            onClicked: dialog.shell.copy_diagnostics()
        }
        Item {
            Layout.fillWidth: true
        }
        ActionButton {
            id: cancel
            objectName: "failure_cancel"
            text: qsTr("Cancel")
            onClicked: dialog.answer("cancel")
        }
        ActionButton {
            objectName: "failure_skip"
            text: qsTr("Skip")
            onClicked: dialog.answer("skip")
        }
        ActionButton {
            objectName: "failure_continue"
            primary: true
            text: qsTr("Continue")
            onClicked: dialog.answer("continue")
        }
    }
}
