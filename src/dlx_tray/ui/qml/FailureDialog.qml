import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Asks what to do with a part of the text that could not be translated.
Popup {
    id: dialog

    required property var shell
    readonly property var failure: shell.failure

    function answer(action: string): void {
        shell.answer_failure(action);
    }

    anchors.centerIn: parent
    width: Math.min(580, parent.width - 2 * Theme.gapHuge)
    padding: Theme.gapHuge
    modal: true
    focus: true
    // Escape is an answer. Nothing else may close the dialog without one.
    closePolicy: Popup.NoAutoClose
    visible: failure.heading !== undefined
    onOpened: {
        cancel.forceActiveFocus(Qt.TabFocusReason);
        cancel.Accessible.announce(failure.heading + " " + failure.reason, Accessible.Assertive);
    }

    Overlay.modal: Rectangle {
        color: Theme.scrim
    }
    background: Rectangle {
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.control
    }
    contentItem: ColumnLayout {
        spacing: Theme.gapMedium
        Accessible.role: Accessible.Dialog
        Accessible.name: title.text
        Accessible.description: heading.text + " " + reason.text
        Keys.onEscapePressed: dialog.answer("cancel")

        RowLayout {
            spacing: Theme.gap

            Icon {
                text: "\uE7BA"
                size: 20
                color: Theme.warn
            }
            ThemedText {
                id: title
                text: qsTr("Translation paused")
                font.pixelSize: Theme.titleText
                font.weight: Font.DemiBold
                Accessible.role: Accessible.Heading
            }
        }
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
                objectName: "failure_continue"
                text: qsTr("Continue")
                onClicked: dialog.answer("continue")
            }
            ActionButton {
                objectName: "failure_skip"
                text: qsTr("Skip")
                onClicked: dialog.answer("skip")
            }
            ActionButton {
                id: cancel
                objectName: "failure_cancel"
                text: qsTr("Cancel")
                onClicked: dialog.answer("cancel")
            }
        }
    }
}
