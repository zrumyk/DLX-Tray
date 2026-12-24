import QtQuick

EntriesPage {
    id: page

    required property var shell
    readonly property var history: shell.history_page

    asking: shell.dialog_open
    entries: history
    name: "history"
    listLabel: qsTr("Translation history")
    searchLabel: qsTr("Search history")
    searchHint: qsTr("Search source text and translations")
    countText: qsTr("Entries: %1").arg(history.count)
    emptyGlyph: "\uE81C"
    emptyTitle: qsTr("History is still empty")
    emptyText: qsTr("Your translations appear here. They are kept only on this computer.")
    onDeleteRequested: history.delete()
    listActions: ActionButton {
        objectName: "history_clear"
        quiet: true
        dangerous: true
        enabled: page.history.can_clear
        text: qsTr("Clear all…")
        onClicked: page.history.ask_to_clear()
    }
    entryActions: StarButton {
        objectName: "history_star"
        // The preview takes only a part of the page.
        bare: page.width < 860
        quiet: true
        saved: page.history.is_saved
        enabled: page.history.can_star
        onClicked: page.history.toggle_saved()
    }
}
