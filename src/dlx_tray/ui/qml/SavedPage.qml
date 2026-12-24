import QtQuick

EntriesPage {
    required property var shell

    asking: shell.dialog_open
    entries: shell.saved_page
    name: "saved"
    listLabel: qsTr("Saved translations")
    searchLabel: qsTr("Search saved translations")
    searchHint: qsTr("Search saved translations")
    countText: qsTr("Saved translations: %1").arg(entries.count)
    emptyGlyph: "\uE734"
    emptyTitle: qsTr("No saved translations yet")
    emptyText: qsTr("Press the star under a translation to keep it here.")
    onDeleteRequested: entries.ask_to_delete()
}
