pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Dialogs

// The programs in which no shortcut works. A click takes one away.
Flow {
    id: apps

    required property var shell
    readonly property var settings: shell.settings_page

    spacing: Theme.gap

    FileDialog {
        id: dialog
        objectName: "ignored_app_dialog"
        title: qsTr("Choose a program")
        nameFilters: [qsTr("Programs (*.exe)")]
        onVisibleChanged: apps.shell.set_file_dialog_open(visible)
        onAccepted: apps.settings.add_app_file(selectedFile)
    }
    Repeater {
        id: chips
        model: apps.settings.ignored_apps

        ActionButton {
            id: chip

            required property string modelData

            objectName: "ignored_app"
            width: Math.min(implicitWidth, apps.width)
            rightPadding: 32
            text: modelData
            hint: (name.truncated ? modelData + "\n" : "") + qsTr("Remove from the list")
            // The chip goes, so the focus needs another place. Its button can be off until then.
            onClicked: {
                const next = add;
                apps.settings.remove_app(modelData);
                next.forceActiveFocus();
            }
            contentItem: ThemedText {
                id: name
                text: chip.text
                elide: Text.ElideRight
                Accessible.ignored: true
            }

            Icon {
                anchors.right: parent.right
                anchors.rightMargin: 12
                height: parent.height
                size: 10
                text: "\uE8BB"
                color: Theme.muted
            }
        }
    }
    ActionButton {
        id: add
        objectName: "ignored_app_add"
        enabled: apps.settings.can_add_app
        glyph: "\uE710"
        opensList: true
        text: qsTr("Add an app")
        onClicked: {
            menu.programs = apps.settings.open_programs();
            menu.popup(add, 0, add.height + 2);
        }
    }
    ThemedMenu {
        id: menu
        objectName: "ignored_app_menu"

        property list<string> programs

        Instantiator {
            model: menu.programs
            delegate: ThemedMenuItem {
                required property string modelData

                text: modelData
                onTriggered: apps.settings.add_app(modelData)
            }
            onObjectAdded: (index, object) => menu.insertItem(index, object as ThemedMenuItem)
            onObjectRemoved: (index, object) => menu.removeItem(object as ThemedMenuItem)
        }
        ThemedMenuItem {
            text: qsTr("Choose a program file…")
            onTriggered: dialog.open()
        }
    }
}
