pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtQuick.Layouts

ColumnLayout {
    id: page

    required property var shell
    readonly property var glossaries: shell.glossaries_page

    // The button or the list that had the focus can be gone with the first or the last glossary.
    readonly property bool empty: glossaries.is_empty
    property bool unsettled: false
    // An open question has the focus.
    readonly property bool asking: shell.dialog_open
    onEmptyChanged: {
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
        let isLost = !focused?.visible;
        for (let item = page as Item; item && !isLost; item = item.parent)
            isLost = item === focused;
        if (!isLost)
            return;
        if (empty)
            firstStep.forceActiveFocus(Qt.OtherFocusReason);
        else
            list.takeFocus();
    }

    spacing: Theme.gapMedium

    FileDialog {
        id: importDialog
        objectName: "import_dialog"
        title: qsTr("Import glossary")
        onVisibleChanged: page.shell.set_file_dialog_open(visible)
        nameFilters: [qsTr("Glossaries (*.csv *.tsv)")]
        onAccepted: page.glossaries.import_file(selectedFile)
    }
    FileDialog {
        id: exportDialog
        objectName: "export_dialog"
        fileMode: FileDialog.SaveFile
        title: qsTr("Export glossary")
        onVisibleChanged: page.shell.set_file_dialog_open(visible)
        nameFilters: [qsTr("CSV glossary (*.csv)"), qsTr("TSV glossary (*.tsv)")]
        onAccepted: page.glossaries.export_file(selectedFile, selectedNameFilter.index === 1)
    }
    EmptyState {
        objectName: "glossaries_empty"
        visible: page.glossaries.is_empty
        Layout.fillWidth: true
        Layout.fillHeight: true
        glyph: "\uE82D"
        title: qsTr("No glossaries yet")
        text: qsTr("A glossary tells the app how to translate your terms. A new one is used at once for its languages.")
        note: qsTr("CSV and TSV files can be imported.")

        ActionButton {
            id: firstStep
            objectName: "glossary_first"
            primary: true
            enabled: page.glossaries.can_create
            glyph: "\uE710"
            text: qsTr("Create…")
            onClicked: page.glossaries.create()
        }
        ActionButton {
            enabled: page.glossaries.can_create
            glyph: "\uE8B5"
            text: qsTr("Import…")
            onClicked: importDialog.open()
        }
    }
    Item {
        visible: !page.glossaries.is_empty
        Layout.fillWidth: true
        Layout.fillHeight: true

        ColumnLayout {
            id: sidebar
            width: Math.round(Math.min(330, parent.width * 0.42))
            height: parent.height
            spacing: Theme.gap

            RowLayout {
                Layout.fillWidth: true
                spacing: 6

                ElidedText {
                    Layout.fillWidth: true
                    Layout.leftMargin: Theme.gapSmall
                    text: qsTr("Glossaries")
                    font.family: Theme.displayFont
                    font.pixelSize: 22
                    font.weight: Font.DemiBold
                    Accessible.role: Accessible.Heading
                    Accessible.name: text
                }
                ActionButton {
                    objectName: "glossary_import"
                    quiet: true
                    enabled: page.glossaries.can_create
                    glyph: "\uE8B5"
                    hint: qsTr("Import…")
                    onClicked: importDialog.open()
                }
                ActionButton {
                    objectName: "glossary_create"
                    primary: true
                    enabled: page.glossaries.can_create
                    glyph: "\uE710"
                    text: sidebar.width > 280 ? qsTr("Create…") : ""
                    hint: text ? "" : qsTr("Create…")
                    onClicked: page.glossaries.create()
                }
            }
            SelectableList {
                id: list
                objectName: "glossary_list"
                Layout.fillWidth: true
                Layout.fillHeight: true
                rowHeight: 62
                label: qsTr("Saved glossaries")
                model: page.glossaries.model
                row: page.glossaries.row
                onSelected: row => page.glossaries.select(row)
                onOpened: page.glossaries.edit()
                onDeletePressed: page.glossaries.ask_to_delete()
                onSpacePressed: if (!page.glossaries.paused) page.glossaries.toggle(row)

                delegate: SelectableRow {
                    id: entry

                    required property string name
                    required property string languages
                    required property bool in_use
                    required property int size
                    required property string replaces
                    // The change that a click would bring besides its own.
                    readonly property string warning: !in_use && replaces ? qsTr("Replaces “%1”").arg(replaces) : ""

                    owner: list
                    label: [name, languages, qsTr("Terms: %1").arg(size), in_use ? qsTr("In use") : warning].filter(Boolean).join(". ")

                    ElidedText {
                        width: parent.width - 52
                        text: entry.name
                        font.weight: Font.DemiBold
                        Accessible.ignored: true
                    }
                    ElidedText {
                        width: parent.width - 52
                        text: `${entry.languages} · ${entry.size}`
                        color: Theme.muted
                        font.pixelSize: Theme.noteText
                        Accessible.ignored: true
                    }
                    ToggleSwitch {
                        objectName: "glossary_toggle_" + entry.index
                        parent: entry
                        anchors.right: parent.right
                        anchors.rightMargin: Theme.gapLarge
                        anchors.verticalCenter: parent.verticalCenter
                        width: 40
                        // The list has the focus, and Space does the same there.
                        focusPolicy: Qt.NoFocus
                        activeFocusOnTab: false
                        enabled: !page.glossaries.paused
                        checked: entry.in_use
                        Accessible.name: qsTr("Use “%1”").arg(entry.name)
                        Accessible.description: entry.warning
                        Accessible.focusable: false
                        ToolTip.visible: hovered && entry.warning
                        ToolTip.delay: 300
                        ToolTip.text: entry.warning
                        onToggled: {
                            page.glossaries.toggle(entry.index);
                            checked = Qt.binding(() => entry.in_use);
                        }
                    }
                }
            }
            ElidedText {
                objectName: "glossary_message"
                Layout.fillWidth: true
                Layout.leftMargin: Theme.gapSmall
                visible: text
                text: page.glossaries.message
                color: Theme.muted
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.leftMargin: Theme.gapSmall
                Layout.rightMargin: Theme.gapLarge + Theme.focusWidth

                ThemedText {
                    Layout.fillWidth: true
                    text: qsTr("Use glossaries")
                    font.pixelSize: Theme.noteText
                    wrapMode: Text.Wrap
                    Accessible.ignored: true
                }
                ToggleSwitch {
                    objectName: "glossaries_switch"
                    checked: !page.glossaries.paused
                    Accessible.name: qsTr("Use glossaries")
                    onToggled: {
                        page.glossaries.set_paused(!checked);
                        checked = Qt.binding(() => !page.glossaries.paused);
                    }
                }
            }
        }
        Rectangle {
            id: sheet
            anchors.left: sidebar.right
            anchors.leftMargin: Theme.gapMedium
            anchors.right: parent.right
            height: parent.height
            radius: Theme.panelRadius
            color: Theme.surface
            border.color: Theme.line
            readonly property bool narrow: width < 460

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: sheet.narrow ? 14 : 22
                anchors.topMargin: Theme.gapLarge
                anchors.bottomMargin: Theme.gapMedium
                visible: page.glossaries.row >= 0
                spacing: Theme.gapMedium

                GridLayout {
                    Layout.fillWidth: true
                    columns: sheet.narrow ? 1 : 2
                    rowSpacing: Theme.gapSmall

                    ColumnLayout {
                        spacing: 2

                        ElidedText {
                            objectName: "glossary_title"
                            Layout.fillWidth: true
                            text: page.glossaries.name
                            font.family: Theme.displayFont
                            font.pixelSize: sheet.narrow ? 20 : 26
                            font.weight: Font.DemiBold
                            Accessible.role: Accessible.Heading
                            Accessible.name: text
                        }
                        ElidedText {
                            objectName: "glossary_details"
                            Layout.fillWidth: true
                            text: page.glossaries.details
                            color: Theme.muted
                            font.pixelSize: Theme.noteText
                            Accessible.role: Accessible.StaticText
                            Accessible.name: text
                        }
                        ElidedText {
                            Layout.fillWidth: true
                            visible: text
                            text: page.glossaries.description
                            color: Theme.muted
                            font.pixelSize: Theme.noteText
                            Accessible.role: Accessible.StaticText
                            Accessible.name: text
                        }
                    }
                    Row {
                        Layout.alignment: Qt.AlignTop
                        spacing: 6

                        ActionButton {
                            objectName: "glossary_edit"
                            quiet: sheet.narrow
                            enabled: page.glossaries.can_change
                            glyph: "\uE70F"
                            text: sheet.narrow ? "" : qsTr("Edit…")
                            hint: text ? "" : qsTr("Edit…")
                            onClicked: page.glossaries.edit()
                        }
                        ActionButton {
                            objectName: "glossary_export"
                            quiet: true
                            enabled: page.glossaries.can_change
                            glyph: "\uEDE1"
                            hint: qsTr("Export…")
                            onClicked: exportDialog.open()
                        }
                        ActionButton {
                            objectName: "glossary_delete"
                            quiet: true
                            dangerous: true
                            enabled: page.glossaries.can_change
                            glyph: "\uE74D"
                            hint: qsTr("Delete…")
                            onClicked: page.glossaries.ask_to_delete()
                        }
                    }
                }
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: Math.max(44, usageRow.implicitHeight + 2 * Theme.gap)
                    radius: Theme.radius
                    color: kind === "asks" ? Theme.warnSoft : kind === "on" || kind === "hint" ? Theme.accentSoft : Theme.sunken
                    border.width: Theme.contrast ? 1 : 0
                    border.color: Theme.line
                    readonly property string kind: page.glossaries.usage_kind

                    GridLayout {
                        id: usageRow
                        anchors.fill: parent
                        anchors.leftMargin: 14
                        anchors.rightMargin: 6
                        // Without room the button stands below the text.
                        columns: sheet.narrow ? 2 : 3
                        columnSpacing: Theme.gapMedium
                        rowSpacing: 0

                        Icon {
                            size: 14
                            text: page.glossaries.usage_kind === "on" ? "\uE73E" : page.glossaries.usage_kind === "off" ? "\uE769" : "\uE946"
                            color: page.glossaries.usage_kind === "asks" ? Theme.warn : ["on", "hint"].includes(page.glossaries.usage_kind) ? Theme.accent : Theme.muted
                        }
                        ColumnLayout {
                            Layout.topMargin: Theme.gap
                            Layout.bottomMargin: Theme.gap
                            spacing: 0

                            ThemedText {
                                objectName: "glossary_usage"
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                text: page.glossaries.usage
                                font.pixelSize: Theme.noteText
                                font.weight: Font.DemiBold
                                Accessible.role: Accessible.StaticText
                                Accessible.name: text
                            }
                            ThemedText {
                                objectName: "glossary_usage_details"
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                text: page.glossaries.usage_details
                                font.pixelSize: Theme.noteText
                                Accessible.role: Accessible.StaticText
                                Accessible.name: text
                            }
                        }
                        ActionButton {
                            objectName: "glossary_use"
                            Layout.columnSpan: sheet.narrow ? 2 : 1
                            Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
                            Layout.bottomMargin: sheet.narrow ? 6 : 0
                            visible: text
                            quiet: true
                            raised: true
                            enabled: page.glossaries.paused || page.glossaries.can_use
                            text: page.glossaries.usage_action
                            onClicked: {
                                page.glossaries.act();
                                // The button is gone now.
                                list.takeFocus();
                            }
                        }
                    }
                }
                TermList {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    prefix: "shown_"
                    model: page.glossaries.terms
                }
                ActionButton {
                    objectName: "glossary_new_term"
                    quiet: true
                    enabled: page.glossaries.can_change
                    glyph: "\uE710"
                    glyphColor: Theme.accent
                    text: qsTr("Add term…")
                    onClicked: page.glossaries.add_term()
                }
            }
        }
    }
}
