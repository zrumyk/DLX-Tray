import QtQuick
import QtQuick.Dialogs
import QtQuick.Layouts

// One file with the data of the app, and the way back from it.
SettingsSection {
    id: section

    required property var shell
    readonly property var backups: shell.backup_controller

    function saveAs(withHistory: bool): void {
        saveDialog.withHistory = withHistory;
        saveDialog.selectedFile = backups.suggested_url;
        saveDialog.open();
    }

    name: qsTr("Backup")

    FileDialog {
        id: saveDialog
        objectName: "backup_save_dialog"

        property bool withHistory: false

        fileMode: FileDialog.SaveFile
        title: qsTr("Save the backup")
        nameFilters: [qsTr("DLX Tray backup (*.dlxbackup)")]
        onVisibleChanged: section.shell.set_file_dialog_open(visible)
        onAccepted: section.backups.make(selectedFile, withHistory)
    }
    FileDialog {
        id: openDialog
        objectName: "backup_open_dialog"
        title: qsTr("Choose a backup")
        nameFilters: [qsTr("DLX Tray backup (*.dlxbackup)")]
        onVisibleChanged: section.shell.set_file_dialog_open(visible)
        onAccepted: section.backups.check(selectedFile)
    }
    Connections {
        target: section.backups
        function onSave_requested(withHistory: bool): void {
            section.saveAs(withHistory);
        }
    }
    ThemedText {
        Layout.fillWidth: true
        text: qsTr("One file with your glossaries, saved translations and settings, to take them to another computer.")
        wrapMode: Text.Wrap
        Accessible.role: Accessible.StaticText
        Accessible.name: text
    }
    ThemedText {
        Layout.fillWidth: true
        text: qsTr("Keys and tokens are never in a backup. On a new computer you have to enter them again.")
        color: Theme.muted
        font.pixelSize: Theme.noteText
        wrapMode: Text.Wrap
        Accessible.role: Accessible.StaticText
        Accessible.name: text
    }
    Flow {
        Layout.fillWidth: true
        spacing: Theme.gap

        ActionButton {
            objectName: "make_backup"
            glyph: "\uE74E"
            text: qsTr("Make a backup…")
            onClicked: section.backups.ask_to_make()
        }
        ActionButton {
            objectName: "restore_backup"
            glyph: "\uE81C"
            text: qsTr("Restore a backup…")
            onClicked: openDialog.open()
        }
    }
    PageNote {
        objectName: "backup_note"
        Layout.fillWidth: true
        visible: text
        color: warns ? Theme.warnSoft : Theme.sunken
        glyph: warns ? "\uE7BA" : "\uE73E"
        warns: section.backups.note_warns
        text: section.backups.note
        actionName: "backup_note_action"
        action: ({
                show: qsTr("Show in folder"),
                again: qsTr("Another folder…"),
                undo: qsTr("Go back")
            })[section.backups.note_action] ?? ""
        onTextChanged: if (text && visible)
            Accessible.announce(text)
        onTriggered: {
            switch (section.backups.note_action) {
            case "show":
                section.backups.show_in_folder();
                break;
            case "again":
                section.saveAs(section.backups.with_history);
                break;
            case "undo":
                section.backups.ask_to_undo();
                break;
            }
        }
    }
}
