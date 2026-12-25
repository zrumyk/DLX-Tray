pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Makes a backup, or shows what is in one before it is restored.
ModalDialog {
    id: dialog

    required property var shell
    readonly property var backups: shell.backup_controller
    readonly property string stage: backups.stage
    readonly property var copy: backups.copy
    readonly property bool merges: merge.checked

    visible: stage
    title: stage === "make" ? qsTr("Make a backup") : stage === "restore" ? qsTr("Restore a backup") : stage === "problem" ? backups.problem.title ?? "" : backups.title
    message: stage === "make" ? warning.text : stage === "restore" ? copy.made ?? "" : backups.problem.text ?? ""
    glyph: stage === "problem" ? "\uE7BA" : stage === "restore" ? "\uE81C" : "\uE74E"
    glyphColor: stage === "problem" ? Theme.warn : Theme.accent
    // Enter must not replace anything.
    safeControl: stage === "make" ? save : close
    onEscaped: backups.cancel()
    onStageChanged: {
        if (stage === "make")
            history.checked = false;
        else if (stage === "restore")
            merge.checked = true;
        if (stage && opened)
            Qt.callLater(focusSafeControl);
    }

    ScrollView {
        id: view
        // In a small window the texts scroll and the buttons stay.
        readonly property real most: dialog.room - 166
        readonly property bool scrolls: body.implicitHeight > most

        Layout.fillWidth: true
        // The frame of the focus stands around the buttons of a choice.
        Layout.leftMargin: -3
        Layout.preferredHeight: Math.min(body.implicitHeight, most)
        visible: body.implicitHeight > 0
        contentWidth: availableWidth
        contentHeight: body.implicitHeight
        ScrollBar.vertical.policy: scrolls ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff

        ColumnLayout {
            id: body
            x: 3
            width: view.width - x - (view.scrolls ? Theme.gapMedium : 0)
            spacing: Theme.gapMedium

            Paragraph {
                objectName: "backup_text"
                visible: dialog.stage === "problem" || dialog.stage === "restore"
                text: dialog.message
            }
            Amount {
                visible: dialog.stage === "make" || dialog.stage === "restore"
                name: qsTr("Glossaries")
                value: dialog.stage === "make" ? dialog.backups.counts.glossaries : dialog.copy.glossaries ?? ""
            }
            Amount {
                visible: dialog.stage === "make" || dialog.stage === "restore"
                name: qsTr("Saved translations")
                value: dialog.stage === "make" ? dialog.backups.counts.saved : dialog.copy.saved ?? ""
            }
            Amount {
                visible: dialog.stage === "make"
                name: qsTr("Settings")
                value: qsTr("yes")
            }
            Amount {
                visible: dialog.stage === "restore"
                name: qsTr("History")
                value: dialog.copy.history ?? ""
            }
            ThemedCheck {
                id: history
                objectName: "backup_history"
                Layout.fillWidth: true
                visible: dialog.stage === "make"
                enabled: dialog.backups.counts.history > 0
                text: qsTr("Add the history (translations: %1)").arg(dialog.backups.counts.history)
            }
            Rectangle {
                Layout.fillWidth: true
                visible: dialog.stage === "make"
                implicitHeight: warning.implicitHeight + 2 * Theme.gap
                radius: Theme.radius
                color: Theme.warnSoft
                border.width: Theme.currentFrame
                border.color: Theme.warn

                Icon {
                    x: Theme.gapMedium
                    anchors.verticalCenter: parent.verticalCenter
                    size: 14
                    text: "\uE7BA"
                    color: Theme.warn
                }
                ThemedText {
                    id: warning
                    objectName: "backup_warning"
                    x: 36
                    y: Theme.gap
                    width: parent.width - x - Theme.gapMedium
                    text: qsTr("The file is not encrypted: anyone who has it can read the texts. Keys and tokens are not in it.")
                    wrapMode: Text.Wrap
                    font.pixelSize: Theme.noteText
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                }
            }
            ButtonGroup {
                id: modes
            }
            Way {
                id: merge
                objectName: "backup_merge"
                other: replace
                text: qsTr("Merge")
                details: dialog.copy.merge ?? ""
            }
            Way {
                id: replace
                objectName: "backup_replace"
                other: merge
                text: qsTr("Replace")
                details: dialog.copy.replace ?? ""
            }
            Paragraph {
                visible: dialog.stage === "restore"
                text: qsTr("The app starts again. For 7 days you can go back to the data as it is now.")
                color: Theme.muted
                font.pixelSize: Theme.noteText
            }
        }
    }
    ProgressBar {
        id: bar
        objectName: "backup_progress"
        Layout.fillWidth: true
        visible: dialog.stage === "work"
        value: dialog.backups.progress
        Accessible.name: dialog.title

        background: Rectangle {
            implicitHeight: 4
            radius: 2
            color: Theme.line
        }
        contentItem: Item {
            Rectangle {
                width: parent.width * bar.position
                height: parent.height
                radius: 2
                color: Theme.accent
            }
        }
    }
    RowLayout {
        Layout.topMargin: Theme.gapSmall
        spacing: Theme.gap

        Item {
            Layout.fillWidth: true
        }
        ActionButton {
            id: close
            objectName: "backup_close"
            primary: dialog.stage === "problem"
            text: dialog.stage === "problem" ? qsTr("Close") : qsTr("Cancel")
            onClicked: dialog.backups.cancel()
        }
        ActionButton {
            id: save
            objectName: "backup_save"
            visible: dialog.stage === "make"
            primary: true
            text: qsTr("Save as…")
            onClicked: dialog.backups.name_file(history.checked)
        }
        ActionButton {
            objectName: "backup_restore"
            visible: dialog.stage === "restore"
            primary: dialog.merges
            dangerous: !dialog.merges
            text: dialog.merges ? qsTr("Merge and restart") : qsTr("Replace and restart")
            onClicked: dialog.backups.request_restore(dialog.merges ? "merge" : "replace")
        }
    }

    component Paragraph: ThemedText {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        Accessible.role: Accessible.StaticText
        Accessible.name: text
    }
    component Amount: RowLayout {
        id: amount

        required property string name
        required property string value

        Accessible.role: Accessible.StaticText
        Accessible.name: `${name}: ${value}`

        ThemedText {
            Layout.fillWidth: true
            text: amount.name
            Accessible.ignored: true
        }
        ThemedText {
            text: amount.value
            font.weight: Font.DemiBold
            Accessible.ignored: true
        }
    }
    component Way: RadioButton {
        id: way

        required property string details
        required property RadioButton other

        Layout.fillWidth: true
        visible: dialog.stage === "restore"
        ButtonGroup.group: modes
        padding: 0
        spacing: Theme.gapMedium
        Accessible.name: text
        Accessible.description: details
        Keys.onUpPressed: choose(other)
        Keys.onDownPressed: choose(other)

        function choose(button: RadioButton): void {
            button.checked = true;
            button.forceActiveFocus(Qt.TabFocusReason);
        }

        indicator: Rectangle {
            width: 20
            height: 20
            radius: 10
            color: way.checked ? Theme.accent : Theme.surface
            border.width: way.checked ? 0 : 1
            border.color: Theme.control

            Rectangle {
                anchors.centerIn: parent
                visible: way.checked
                width: 8
                height: 8
                radius: 4
                color: Theme.accentInk
            }
            Rectangle {
                visible: way.activeFocus && Theme.showsFocus
                anchors.fill: parent
                anchors.margins: -3
                radius: 13
                color: "transparent"
                border.width: Theme.focusWidth
                border.color: Theme.ink
            }
        }
        contentItem: ColumnLayout {
            spacing: 0

            ThemedText {
                Layout.fillWidth: true
                Layout.leftMargin: way.indicator.width + way.spacing
                text: way.text
                font.weight: way.checked ? Font.DemiBold : Font.Normal
                Accessible.ignored: true
            }
            ThemedText {
                Layout.fillWidth: true
                Layout.leftMargin: way.indicator.width + way.spacing
                text: way.details
                color: Theme.muted
                font.pixelSize: Theme.noteText
                wrapMode: Text.Wrap
                Accessible.ignored: true
            }
        }
    }
}
