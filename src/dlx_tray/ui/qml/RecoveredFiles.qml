pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Dialogs
import QtQuick.Layouts

// Translations that nobody had saved when the app ended. They stay here until the user decides.
Rectangle {
    id: sheet

    required property var shell
    readonly property var recovery: shell.recovered_files
    readonly property var files: recovery.files
    readonly property var first: files[0] ?? null
    readonly property bool single: files.length === 1
    readonly property bool busy: shell.operations_controller.is_busy
    readonly property real neededHeight: content.implicitHeight + 2 * content.anchors.margins

    signal openRequested

    function takeFocus(): void {
        save.forceActiveFocus(Qt.OtherFocusReason);
    }
    function keepFocus(): void {
        // A question has the focus until its answer.
        if (files.length && visible && !shell.dialog_open)
            takeFocus();
    }
    function saveAll(): void {
        folderDialog.currentFolder = shell.originals_folder(true);
        folderDialog.open();
    }
    function saveOne(key: string): void {
        const url = shell.recovered_url(key);
        saveDialog.key = key;
        saveDialog.selectedFile = url;
        saveDialog.nameFilters = [`*${url.toString().slice(url.toString().lastIndexOf("."))}`];
        saveDialog.open();
    }

    // The row with the focus can be gone.
    onFilesChanged: Qt.callLater(keepFocus)

    radius: Theme.panelRadius
    color: Theme.surface
    border.color: Theme.line

    FileDialog {
        id: saveDialog
        objectName: "recovered_save_dialog"

        property string key

        fileMode: FileDialog.SaveFile
        title: qsTr("Save translation")
        onVisibleChanged: sheet.shell.set_file_dialog_open(visible)
        onAccepted: sheet.shell.save_recovered(key, selectedFile)
    }
    FolderDialog {
        id: folderDialog
        objectName: "recovered_folder_dialog"
        title: qsTr("Save all translations")
        onVisibleChanged: sheet.shell.set_file_dialog_open(visible)
        onAccepted: sheet.shell.save_all_recovered(selectedFolder)
    }
    ColumnLayout {
        id: content
        anchors.fill: parent
        anchors.margins: 14
        spacing: Theme.gapMedium

        PageNote {
            objectName: "recovered_note"
            Layout.fillWidth: true
            color: Theme.sunken
            glyph: "\uE81C"
            text: sheet.single ? qsTr("The app was closed before this translation was saved: %1, %2.").arg(sheet.first.name).arg(sheet.first.time) : qsTr("The app was closed before these translations were saved: %1.").arg(sheet.files.length)
        }
        FileCard {
            visible: sheet.single
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 150
            prefix: "recovered_"
            kind: sheet.first?.kind ?? ""
            translated: true
            name: sheet.first?.name ?? ""
            line: qsTr("Translated. Not saved yet.")
            lineColor: Theme.warn
        }
        Repeater {
            model: sheet.single ? [] : sheet.files

            Rectangle {
                id: row

                required property var modelData

                Layout.fillWidth: true
                implicitHeight: 50
                radius: 10
                color: Theme.sunken
                border.width: Theme.contrast ? 1 : 0
                border.color: Theme.line

                KindBadge {
                    id: badge
                    x: 10
                    anchors.verticalCenter: parent.verticalCenter
                    kind: row.modelData.kind
                }
                ColumnLayout {
                    anchors.left: badge.right
                    anchors.leftMargin: Theme.gapMedium
                    anchors.right: actions.left
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 0

                    ElidedText {
                        objectName: "recovered_name"
                        Layout.fillWidth: true
                        text: row.modelData.name
                        elide: Text.ElideMiddle
                        font.weight: Font.DemiBold
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                    ThemedText {
                        Layout.fillWidth: true
                        text: row.modelData.time
                        elide: Text.ElideRight
                        color: Theme.muted
                        font.pixelSize: Theme.noteText
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                }
                Row {
                    id: actions
                    anchors.right: parent.right
                    anchors.rightMargin: 6
                    anchors.verticalCenter: parent.verticalCenter

                    ActionButton {
                        objectName: "recovered_save_one"
                        quiet: true
                        enabled: !sheet.busy
                        glyph: "\uE74E"
                        hint: qsTr("Save %1…").arg(row.modelData.name)
                        onClicked: sheet.saveOne(row.modelData.key)
                    }
                    ActionButton {
                        objectName: "recovered_delete_one"
                        quiet: true
                        enabled: !sheet.busy
                        glyph: "\uE711"
                        glyphColor: Theme.muted
                        hint: qsTr("Delete %1").arg(row.modelData.name)
                        onClicked: sheet.shell.ask_to_delete_recovered([row.modelData.key])
                    }
                }
            }
        }
        Item {
            visible: !sheet.single
            Layout.fillHeight: true
        }
        PageNote {
            objectName: "recovered_problem"
            Layout.fillWidth: true
            visible: text
            warns: true
            glyph: "\uE7BA"
            text: sheet.recovery.problem
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.gap

            ActionButton {
                objectName: "recovered_open"
                quiet: true
                enabled: !sheet.busy
                glyph: "\uE8E5"
                text: sheet.width > 480 ? qsTr("Open file…") : ""
                hint: text ? "" : qsTr("Open file…")
                onClicked: sheet.openRequested()
            }
            Item {
                Layout.fillWidth: true
            }
            ActionButton {
                objectName: "recovered_delete"
                quiet: true
                dangerous: true
                enabled: !sheet.busy
                text: sheet.single ? qsTr("Delete") : qsTr("Delete all")
                onClicked: sheet.shell.ask_to_delete_recovered(sheet.files.map(file => file.key))
            }
            ActionButton {
                id: save
                objectName: "recovered_save"
                primary: true
                enabled: !sheet.busy
                glyph: "\uE74E"
                text: sheet.single ? qsTr("Save…") : qsTr("Save all…")
                onClicked: sheet.single ? sheet.saveOne(sheet.first.key) : sheet.saveAll()
            }
        }
    }
}
