pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Item {
    id: page

    required property var shell
    readonly property var history: shell.history_page

    ColumnLayout {
        id: sidebar
        width: Math.round(Math.min(380, parent.width * 0.42))
        height: parent.height
        spacing: Theme.gap

        SearchBox {
            objectName: "history_search"
            Layout.fillWidth: true
            enabled: page.history.can_search
            placeholderText: qsTr("Search source text and translations")
            Accessible.name: qsTr("Search history")
            onTextChanged: page.history.search(text)
        }
        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            radius: Theme.panelRadius
            color: Theme.surface
            border.width: list.activeFocus ? Theme.focusWidth : 1
            border.color: list.activeFocus ? Theme.ink : Theme.line

            ListView {
                id: list
                objectName: "history_list"
                anchors.fill: parent
                anchors.margins: Theme.focusWidth
                clip: true
                activeFocusOnTab: true
                keyNavigationEnabled: false
                boundsBehavior: Flickable.StopAtBounds
                model: page.history.model
                Accessible.role: Accessible.List
                Accessible.name: qsTr("Saved translations")
                ScrollBar.vertical: ScrollBar {
                    Accessible.name: qsTr("Saved translations")
                }

                readonly property int pageRows: Math.max(1, Math.floor(height / 80) - 1)

                Keys.onPressed: event => {
                    const last = count - 1;
                    const targets = {
                        [Qt.Key_Up]: currentIndex - 1,
                        [Qt.Key_Down]: currentIndex + 1,
                        [Qt.Key_PageUp]: currentIndex - pageRows,
                        [Qt.Key_PageDown]: currentIndex + pageRows,
                        [Qt.Key_Home]: 0,
                        [Qt.Key_End]: last
                    };
                    if (event.key in targets)
                        page.history.select(Math.max(0, Math.min(last, targets[event.key])));
                    else if (event.key === Qt.Key_Delete && !event.isAutoRepeat)
                        page.history.delete();
                    else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && !event.isAutoRepeat)
                        page.history.open();
                    else
                        return;
                    event.accepted = true;
                }
                Connections {
                    target: page.history
                    function onSelection_changed(): void {
                        list.currentIndex = page.history.row;
                    }
                }

                delegate: Rectangle {
                    id: entry

                    required property int index
                    required property string when
                    required property string languages
                    required property string source
                    required property string target

                    width: ListView.view.width
                    height: 80
                    color: ListView.isCurrentItem ? Theme.accentSoft : pointer.hovered ? Theme.hover : "transparent"
                    Accessible.role: Accessible.ListItem
                    Accessible.name: [when, languages, source, target].join(". ")
                    Accessible.selectable: true
                    Accessible.selected: ListView.isCurrentItem
                    Accessible.focusable: true
                    Accessible.focused: ListView.isCurrentItem && list.activeFocus
                    Accessible.onPressAction: page.history.select(index)

                    HoverHandler {
                        id: pointer
                    }
                    TapHandler {
                        onTapped: {
                            list.forceActiveFocus();
                            page.history.select(entry.index);
                        }
                        onDoubleTapped: page.history.open()
                    }
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.leftMargin: Theme.gapLarge
                        anchors.rightMargin: Theme.gapLarge
                        anchors.topMargin: Theme.gap
                        anchors.bottomMargin: Theme.gap
                        spacing: 0

                        RowLayout {
                            spacing: Theme.gap

                            ThemedText {
                                text: entry.when
                                color: Theme.muted
                                font.pixelSize: Theme.smallText
                                Accessible.ignored: true
                            }
                            ElidedText {
                                Layout.fillWidth: true
                                text: entry.languages
                                horizontalAlignment: Text.AlignRight
                                color: Theme.muted
                                font.pixelSize: Theme.smallText
                                Accessible.ignored: true
                            }
                        }
                        ThemedText {
                            Layout.fillWidth: true
                            text: entry.source
                            elide: Text.ElideRight
                            font.weight: Font.DemiBold
                            Accessible.ignored: true
                        }
                        ThemedText {
                            Layout.fillWidth: true
                            text: entry.target
                            elide: Text.ElideRight
                            color: Theme.muted
                            Accessible.ignored: true
                        }
                    }
                    Rectangle {
                        anchors.bottom: parent.bottom
                        width: parent.width
                        height: 1
                        color: Theme.line
                    }
                }
            }
        }
        RowLayout {
            spacing: Theme.gap

            ElidedText {
                objectName: "history_message"
                Layout.fillWidth: true
                Layout.leftMargin: Theme.gapSmall
                text: page.history.message || qsTr("Entries: %1").arg(page.history.count)
                color: Theme.muted
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            ActionButton {
                objectName: "history_clear"
                dangerous: true
                enabled: page.history.can_clear
                text: qsTr("Clear all")
                onClicked: page.history.ask_to_clear()
            }
        }
    }
    Rectangle {
        anchors.left: sidebar.right
        anchors.leftMargin: Theme.gapMedium
        anchors.right: parent.right
        height: parent.height
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.line

        ColumnLayout {
            anchors.fill: parent
            visible: page.history.row >= 0
            spacing: 0

            ElidedText {
                objectName: "history_heading"
                Layout.fillWidth: true
                Layout.margins: Theme.gapLarge
                Layout.leftMargin: Theme.gapLarge + Theme.gapSmall
                Layout.bottomMargin: 0
                text: page.history.heading
                color: Theme.muted
                font.pixelSize: Theme.noteText
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            PreviewText {
                paneName: "history_source"
                heading: qsTr("Source text")
                language: page.history.source_language
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            PreviewText {
                paneName: "history_target"
                heading: qsTr("Translation result")
                language: page.history.target_language
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.margins: 10
                spacing: Theme.gap

                Item {
                    Layout.fillWidth: true
                }
                ActionButton {
                    objectName: "history_delete"
                    dangerous: true
                    enabled: page.history.can_change
                    text: qsTr("Delete")
                    onClicked: page.history.delete()
                }
                ActionButton {
                    objectName: "history_open"
                    primary: true
                    enabled: page.history.can_change
                    text: page.width > 700 ? qsTr("Open in editors") : qsTr("Open")
                    onClicked: page.history.open()
                }
            }
        }
    }

    component PreviewText: ColumnLayout {
        id: preview

        required property string paneName
        required property string heading
        required property string language

        Layout.preferredHeight: 1
        spacing: 0

        ElidedText {
            Layout.fillWidth: true
            Layout.leftMargin: Theme.gapLarge + Theme.gapSmall
            Layout.topMargin: Theme.gapMedium
            text: preview.language
            color: Theme.muted
            font.pixelSize: Theme.noteText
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
        }
    }
}
