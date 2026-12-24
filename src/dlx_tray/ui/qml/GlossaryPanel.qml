pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Switches, chooses and extends the glossaries beside the text. Nothing here sends a request.
Popup {
    id: panel

    required property var glossaries
    property bool adding: false
    // A new term is confirmed until the next choice.
    property bool added: false
    readonly property var rows: glossaries.rows
    readonly property var pairRows: rows.filter(row => !row.any_language || glossaries.detects)
    readonly property var anyRows: rows.filter(row => row.any_language && !glossaries.detects)

    signal allRequested

    // Where the panel begins in the window, which limits its height. A longer list scrolls.
    property real upperEdge: 0
    readonly property real room: (Overlay.overlay?.height ?? Infinity) - upperEdge - Theme.gap

    width: 348
    transformOrigin: Popup.TopRight
    enter: PopupIn {}
    height: Math.min(implicitHeight, room)
    padding: 12
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
    onAboutToShow: {
        measure();
        adding = added = false;
        glossaries.open();
    }
    // Keys work from the first moment, not only after the opening animation.
    onVisibleChanged: if (visible) pause.forceActiveFocus(Qt.PopupFocusReason)
    // A small window can scroll the page to the focused button first.
    onOpened: measure()

    function measure(): void {
        upperEdge = parent.mapToItem(null, 0, y).y;
    }
    function startAdding(): void {
        adding = true;
        added = false;
        term.clear();
        equivalent.clear();
        term.forceActiveFocus(Qt.OtherFocusReason);
    }
    function choose(id: int, chosen: bool): void {
        added = false;
        glossaries.choose(id, chosen);
    }
    function add(): void {
        glossaries.add_term(term.text, equivalent.text);
    }

    // A choice changes what happens to the terms, and the eyes of the user can be elsewhere.
    readonly property string explanation: glossaries.explanation
    onExplanationChanged: if (opened) contentItem.Accessible.announce(explanation)

    Connections {
        target: panel.glossaries

        function onTerm_added(): void {
            if (!panel.adding)
                return;
            panel.adding = false;
            panel.added = true;
            pause.forceActiveFocus(Qt.OtherFocusReason);
            panel.contentItem.Accessible.announce(qsTr("Term added."));
        }
    }

    background: Rectangle {
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.control
    }
    contentItem: ColumnLayout {
        spacing: 2
        Accessible.role: Accessible.Dialog
        Accessible.name: qsTr("Glossaries")

        ColumnLayout {
            visible: !panel.adding
            spacing: 2

            RowLayout {
                Layout.leftMargin: 12
                Layout.rightMargin: 12
                Layout.preferredHeight: 40

                ThemedText {
                    Layout.fillWidth: true
                    text: qsTr("Use glossaries")
                    font.weight: Font.DemiBold
                    Accessible.ignored: true
                }
                ToggleSwitch {
                    id: pause
                    objectName: "glossary_switch"
                    checked: !panel.glossaries.paused
                    Accessible.name: qsTr("Use glossaries")
                    onToggled: {
                        panel.added = false;
                        panel.glossaries.set_paused(!checked);
                        checked = Qt.binding(() => !panel.glossaries.paused);
                    }
                }
            }
            ElidedText {
                Layout.fillWidth: true
                Layout.leftMargin: 12
                Layout.rightMargin: 12
                Layout.preferredHeight: 26
                text: panel.glossaries.heading
                color: Theme.muted
                font.pixelSize: Theme.noteText
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            ThemedText {
                Layout.fillWidth: true
                Layout.margins: 12
                Layout.topMargin: 4
                visible: panel.rows.length === 0 && panel.glossaries.can_change
                text: qsTr("No glossary for these languages yet. Add a term, and the app creates one.")
                wrapMode: Text.Wrap
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            // A long list scrolls, and the rest of the panel stays.
            Flickable {
                id: list
                objectName: "glossary_choices"
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: Math.min(choices.height, 75)
                Layout.preferredHeight: Math.min(choices.height, 4.5 * 50)
                Layout.maximumHeight: Layout.preferredHeight
                visible: panel.rows.length > 0
                contentHeight: choices.height
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar {}

                function reveal(item: Item): void {
                    const top = item.mapToItem(choices, 0, 0).y;
                    contentY = Math.max(Math.min(contentY, top), top + item.height - height);
                }

                Column {
                    id: choices
                    width: list.width

                    component Choice: GlossaryChoice {
                        required property var modelData

                        objectName: "glossary_choice_" + modelData.id
                        width: choices.width
                        name: modelData.name
                        details: modelData.details
                        chosen: panel.glossaries.chosen.includes(modelData.id)
                        locked: panel.glossaries.paused
                        onActiveFocusChanged: if (activeFocus) list.reveal(this)
                    }

                    Repeater {
                        model: panel.pairRows

                        Choice {
                            several: panel.glossaries.detects
                            onClicked: panel.choose(modelData.id, several ? !chosen : true)
                        }
                    }
                    GlossaryChoice {
                        objectName: "glossary_choice_none"
                        visible: !panel.glossaries.detects && panel.pairRows.length > 0
                        width: choices.width
                        name: qsTr("None of these")
                        details: qsTr("Only for this pair")
                        chosen: !panel.pairRows.some(row => panel.glossaries.chosen.includes(row.id))
                        locked: panel.glossaries.paused
                        onActiveFocusChanged: if (activeFocus) list.reveal(this)
                        onClicked: panel.glossaries.choose_none()
                    }
                    Item {
                        visible: panel.anyRows.length > 0 && panel.pairRows.length > 0
                        width: choices.width
                        height: 7

                        Rectangle {
                            anchors.verticalCenter: parent.verticalCenter
                            x: 12
                            width: parent.width - 24
                            height: 1
                            color: Theme.line
                        }
                    }
                    Repeater {
                        model: panel.anyRows

                        Choice {
                            several: true
                            onClicked: panel.choose(modelData.id, !chosen)
                        }
                    }
                }
            }
            RowLayout {
                Layout.leftMargin: 12
                Layout.rightMargin: 12
                Layout.topMargin: 6
                Layout.bottomMargin: 6
                visible: panel.rows.length > 0 || panel.glossaries.paused
                spacing: Theme.gap

                Icon {
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredHeight: 18
                    size: 13
                    text: panel.added || panel.glossaries.inserts ? "\uE73E" : panel.glossaries.paused ? "\uE769" : "\uE946"
                    color: ["on", "hint"].includes(panel.glossaries.state) ? Theme.accent : Theme.muted
                }
                ThemedText {
                    objectName: "glossary_explanation"
                    Layout.fillWidth: true
                    text: (panel.added ? qsTr("Term added.") + " " : "") + panel.glossaries.explanation
                    wrapMode: Text.Wrap
                    font.pixelSize: Theme.noteText
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                }
            }
            ErrorText {
                Layout.fillWidth: true
                Layout.leftMargin: 12
                Layout.rightMargin: 12
                visible: text
                text: panel.glossaries.message
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            RowLayout {
                Layout.topMargin: 6
                spacing: 2

                ActionButton {
                    objectName: "glossary_add_term"
                    quiet: true
                    glyph: "\uE710"
                    text: qsTr("Add term…")
                    onClicked: panel.startAdding()
                }
                ActionButton {
                    objectName: "glossary_all"
                    quiet: true
                    text: qsTr("All glossaries…")
                    onClicked: {
                        panel.close();
                        panel.allRequested();
                    }
                }
            }
        }
        ColumnLayout {
            visible: panel.adding
            Layout.margins: 12
            Layout.topMargin: 4
            Layout.bottomMargin: 4
            spacing: 6

            ThemedText {
                Layout.bottomMargin: 4
                text: qsTr("New term")
                font.weight: Font.DemiBold
                Accessible.role: Accessible.Heading
            }
            ThemedText {
                text: panel.glossaries.term_label
                color: Theme.muted
                font.pixelSize: Theme.noteText
                Accessible.ignored: true
            }
            InputField {
                id: term
                objectName: "new_term"
                Layout.fillWidth: true
                Accessible.name: panel.glossaries.term_label
                onAccepted: equivalent.forceActiveFocus(Qt.TabFocusReason)
            }
            ThemedText {
                text: panel.glossaries.equivalent_label
                color: Theme.muted
                font.pixelSize: Theme.noteText
                Accessible.ignored: true
            }
            InputField {
                id: equivalent
                objectName: "new_equivalent"
                Layout.fillWidth: true
                Accessible.name: panel.glossaries.equivalent_label
                onAccepted: panel.add()
            }
            ElidedText {
                Layout.fillWidth: true
                text: panel.glossaries.receiver
                textFormat: Text.PlainText
                color: Theme.muted
                font.pixelSize: Theme.noteText
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            ThemedText {
                objectName: "receiver_note"
                Layout.fillWidth: true
                visible: text
                text: panel.glossaries.receiver_note
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                font.pixelSize: Theme.noteText
                color: Theme.warn
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            ErrorText {
                Layout.fillWidth: true
                visible: text
                text: panel.glossaries.message
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                Layout.topMargin: 4
                spacing: Theme.gap

                ActionButton {
                    objectName: "new_term_cancel"
                    text: qsTr("Cancel")
                    onClicked: {
                        panel.adding = false;
                        pause.forceActiveFocus(Qt.OtherFocusReason);
                    }
                }
                ActionButton {
                    objectName: "new_term_add"
                    primary: true
                    enabled: panel.glossaries.can_change
                    text: qsTr("Add")
                    onClicked: panel.add()
                }
            }
        }
    }
}
