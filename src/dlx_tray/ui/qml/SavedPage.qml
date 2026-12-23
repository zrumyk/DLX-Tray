import QtQuick

EntriesPage {
    required property var shell

    entries: shell.saved_page
    name: "saved"
    listLabel: qsTr("Saved translations")
    searchLabel: qsTr("Search saved translations")
    searchHint: qsTr("Search saved translations")
    countText: qsTr("Saved translations: %1").arg(entries.count)
    onDeleteRequested: entries.ask_to_delete()
}
