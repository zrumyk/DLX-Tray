pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// A searched list of translations with a preview of the selected one.
Item {
    id: page

    required property var entries
    // The start of the object names.
    required property string name
    required property string listLabel
    required property string searchLabel
    required property string searchHint
    required property string countText
    // What stands on the page without entries.
    required property string emptyGlyph
    required property string emptyTitle
    required property string emptyText
    readonly property string situation: entries.situation
    // Without any entry there is nothing to search for either.
    readonly property bool bare: ["empty", "off"].includes(situation) || (situation === "failed" && !search.text)
    // Buttons under the list and before those of the preview.
    property alias listActions: listBar.data
    property alias entryActions: actions.data

    signal deleteRequested
    signal textRequested
    signal settingsRequested

    // An open question has the focus.
    property bool asking: false
    property bool unsettled: false

    // The button or the list that had the focus can be gone.
    onSituationChanged: {
        unsettled = true;
        Qt.callLater(keepFocus);
    }
    onAskingChanged: Qt.callLater(keepFocus)
    Window.onActiveChanged: Qt.callLater(keepFocus)

    function keepFocus(): void {
        // Without an active window nothing has the focus, which says nothing.
        if (!unsettled || asking || !Window.active)
            return;
        unsettled = false;
        if (!visible)
            return;
        const focused = Window.activeFocusItem;
        // A focus that was lost falls back to something around the page.
        let isLost = !focused?.visible;
        for (let item = page as Item; item && !isLost; item = item.parent)
            isLost = item === focused;
        if (!isLost)
            return;
        if (bare)
            firstStep.forceActiveFocus(Qt.OtherFocusReason);
        else if (situation === "list")
            list.takeFocus();
    }

    EmptyState {
        objectName: page.name + "_empty"
        visible: page.situation !== "list" && page.situation !== "loading"
        x: page.bare ? 0 : sidebar.width + Theme.gapMedium
        width: parent.width - x
        height: parent.height
        glyph: page.situation === "nothing" ? "\uE721" : page.situation === "failed" ? "\uE7BA" : page.emptyGlyph
        title: {
            switch (page.situation) {
            case "nothing":
                return qsTr("Nothing found");
            case "failed":
                return page.entries.message;
            case "off":
                return qsTr("History is off");
            }
            return page.emptyTitle;
        }
        text: page.situation === "nothing" ? qsTr("Try another word or a part of it.") : page.situation === "off" ? qsTr("There are no old entries, and new ones are not added.") : page.situation === "failed" ? "" : page.emptyText

        ActionButton {
            objectName: page.name + "_clear_search"
            visible: page.situation === "nothing"
            text: qsTr("Clear the search")
            onClicked: {
                search.clear();
                // This button goes away with the search, and would take the focus along.
                Qt.callLater(search.forceActiveFocus, Qt.OtherFocusReason);
            }
        }
        ActionButton {
            id: firstStep
            objectName: page.name + "_first_step"
            visible: page.bare || page.situation === "failed"
            primary: page.situation === "empty"
            text: page.situation === "off" ? qsTr("Open settings") : page.situation === "failed" ? qsTr("Try again") : qsTr("Translate a text")
            onClicked: {
                if (page.situation === "off")
                    page.settingsRequested();
                else if (page.situation === "failed")
                    page.entries.reload();
                else
                    page.textRequested();
            }
        }
    }

    ColumnLayout {
        id: sidebar
        visible: !page.bare
        width: Math.round(Math.min(380, parent.width * 0.42))
        height: parent.height
        spacing: Theme.gap

        SearchBox {
            id: search
            objectName: page.name + "_search"
            Layout.fillWidth: true
            enabled: page.entries.can_search
            placeholderText: page.searchHint
            Accessible.name: page.searchLabel
            onTextChanged: page.entries.search(text)
        }
        SelectableList {
            id: list
            objectName: page.name + "_list"
            Layout.fillWidth: true
            Layout.fillHeight: true
            rowHeight: 78
            label: page.listLabel
            model: page.entries.model
            row: page.entries.row
            onSelected: row => page.entries.select(row)
            onOpened: page.entries.open()
            onDeletePressed: page.deleteRequested()

            delegate: SelectableRow {
                id: entry

                required property string when
                required property string languages
                required property string source
                required property string target
                required property bool saved
                required property bool by_ai

                owner: list
                label: [saved ? qsTr("Saved") : "", by_ai ? qsTr("AI") : "", when, languages, source, target].filter(Boolean).join(". ")

                Item {
                    width: parent.width
                    height: time.height

                    ThemedText {
                        id: time
                        text: entry.when
                        color: Theme.muted
                        font.pixelSize: Theme.smallText
                        Accessible.ignored: true
                    }
                    Icon {
                        id: star
                        visible: entry.saved
                        anchors.left: time.right
                        anchors.leftMargin: visible ? Theme.gap : 0
                        width: visible ? size : 0
                        height: time.height
                        size: 12
                        text: "\uE735"
                        color: Theme.accent
                    }
                    ElidedText {
                        anchors.left: star.right
                        anchors.leftMargin: Theme.gap
                        anchors.right: parent.right
                        text: entry.languages
                        horizontalAlignment: Text.AlignRight
                        color: Theme.muted
                        font.pixelSize: Theme.smallText
                        Accessible.ignored: true
                    }
                }
                Item {
                    width: parent.width
                    height: first.height

                    ThemedText {
                        id: first
                        width: parent.width - (sign.visible ? sign.width + Theme.gap : 0)
                        text: entry.source
                        elide: Text.ElideRight
                        font.weight: Font.DemiBold
                        Accessible.ignored: true
                    }
                    // Beside the languages it would cut their names in a narrow window.
                    AiSign {
                        id: sign
                        objectName: "entry_ai"
                        visible: entry.by_ai
                        small: true
                        onBar: false
                        anchors.right: parent.right
                        anchors.verticalCenter: first.verticalCenter
                    }
                }
                ThemedText {
                    width: parent.width
                    text: entry.target
                    elide: Text.ElideRight
                    color: Theme.muted
                    Accessible.ignored: true
                }
            }
        }
        RowLayout {
            spacing: Theme.gap

            ElidedText {
                objectName: page.name + "_message"
                Layout.fillWidth: true
                Layout.leftMargin: Theme.gapMedium
                font.pixelSize: Theme.noteText
                text: page.situation === "nothing" ? qsTr("Matches: %1").arg(0) : page.entries.message || page.countText
                color: Theme.muted
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            RowLayout {
                id: listBar
            }
        }
    }
    ColumnLayout {
        visible: page.entries.row >= 0
        anchors.left: sidebar.right
        anchors.leftMargin: Theme.gapMedium
        anchors.right: parent.right
        height: parent.height
        spacing: Theme.sheetGap

        RowLayout {
            Layout.fillWidth: true
            spacing: 6

            ThemedText {
                objectName: page.name + "_heading"
                Layout.fillWidth: true
                Layout.leftMargin: 6
                text: page.entries.heading
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
                color: Theme.muted
                font.pixelSize: Theme.noteText
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            RowLayout {
                id: actions
            }
            ActionButton {
                objectName: page.name + "_delete"
                quiet: true
                dangerous: true
                enabled: page.entries.can_change
                glyph: "\uE74D"
                hint: qsTr("Delete")
                onClicked: page.deleteRequested()
            }
            ActionButton {
                objectName: page.name + "_open"
                primary: true
                enabled: page.entries.can_change
                text: qsTr("Open")
                hint: qsTr("Open on the Text page")
                onClicked: page.entries.open()
            }
        }
        PreviewSheet {
            paneName: page.name + "_source"
            heading: qsTr("Source text")
            language: page.entries.source_language
            color: Theme.surface
            border.width: 1
        }
        PreviewSheet {
            paneName: page.name + "_target"
            heading: qsTr("Translation result")
            language: page.entries.target_language
            color: Theme.result
            border.width: Theme.contrast ? 1 : 0
        }
    }

    component PreviewSheet: Rectangle {
        id: preview

        required property string paneName
        required property string heading
        required property string language

        Layout.fillWidth: true
        Layout.fillHeight: true
        // Both sheets have the same height.
        Layout.preferredHeight: 1
        radius: Theme.panelRadius
        border.color: Theme.line

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 1
            spacing: 0

            ElidedText {
                Layout.fillWidth: true
                Layout.leftMargin: Theme.gapLarge
                Layout.rightMargin: Theme.gapLarge
                Layout.topMargin: 10
                text: preview.language
                font.family: Theme.displayFont
                font.pixelSize: Theme.readingText
                font.weight: Font.DemiBold
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            TextPane {
                objectName: preview.paneName + "_pane"
                Layout.fillWidth: true
                Layout.fillHeight: true
                editorName: preview.paneName + "_text"
                label: preview.heading
                placeholder: ""
                readOnly: true
                textSize: Theme.previewText
            }
        }
    }
}
