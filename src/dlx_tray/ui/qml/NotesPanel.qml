pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// The notes of AI as a list, for the text or for one file.
Rectangle {
    id: panel

    // Rows with a kind, a text and the number of the paragraph.
    required property var notes
    // Only the Text page can show the place of a note.
    property int chosen: -1
    property bool ofFile: false
    property bool closes: true
    // A part of another panel has no frame and no button of its own.
    property bool inner: false
    property string closeHint: qsTr("Close the notes")
    // What stands here before there are notes.
    property string placeholder
    property string prefix
    // Beside the texts the user can drag the border. Below them the panel takes the whole width.
    property bool beside: true
    property real chosenWidth: 260
    property real largestWidth: 260

    // Whether the keyboard is in it.
    readonly property bool held: list.activeFocus || close.activeFocus

    signal picked(index: int)
    signal closed

    function takeFocus(): void {
        (list.count ? list : close).forceActiveFocus(Qt.OtherFocusReason);
    }

    radius: Theme.panelRadius
    color: Theme.surface
    border.width: list.activeFocus && Theme.showsFocus ? Theme.focusWidth : inner ? 0 : 1
    border.color: list.activeFocus && Theme.showsFocus ? Theme.ink : Theme.line
    Accessible.role: Accessible.Pane
    Accessible.name: title.text

    PaneDivider {
        objectName: panel.prefix + "notes_divider"
        visible: panel.beside
        x: -width
        width: Theme.gapMedium
        height: parent.height
        onMoved: distance => panel.chosenWidth = Math.max(200, Math.min(panel.largestWidth, panel.width - distance))
    }
    ThemedText {
        id: title
        objectName: panel.prefix + "notes_title"
        x: 16
        y: 12
        text: panel.ofFile ? qsTr("Notes: %1").arg(panel.notes.length) : qsTr("Notes")
        font.pixelSize: 16
        font.weight: Font.DemiBold
        Accessible.role: Accessible.Heading
        Accessible.name: text
    }
    ActionButton {
        id: close
        objectName: panel.prefix + "notes_close"
        visible: !panel.inner
        anchors.right: parent.right
        anchors.rightMargin: 8
        y: 6
        enabled: panel.closes
        quiet: true
        glyph: "\uE711"
        glyphColor: Theme.muted
        hint: panel.closeHint
        onClicked: panel.closed()
    }
    ThemedText {
        objectName: panel.prefix + "notes_placeholder"
        visible: panel.notes.length === 0
        x: 16
        y: 46
        width: parent.width - 32
        text: panel.placeholder
        color: Theme.muted
        font.pixelSize: Theme.noteText
        wrapMode: Text.Wrap
        Accessible.role: Accessible.StaticText
        Accessible.name: text
    }
    ListView {
        id: list
        objectName: panel.prefix + "notes_list"
        visible: count > 0
        anchors.fill: parent
        anchors.margins: 8
        anchors.topMargin: 44
        clip: true
        spacing: 4
        boundsBehavior: Flickable.StopAtBounds
        activeFocusOnTab: true
        model: panel.notes
        // The place in the text chooses too, so the list follows and never leads by itself.
        currentIndex: panel.chosen
        highlightFollowsCurrentItem: false
        onCurrentIndexChanged: {
            if (currentIndex < 0)
                return;
            positionViewAtIndex(currentIndex, ListView.Contain);
            // A long note begins at the top.
            if (itemAtIndex(currentIndex)?.height > height)
                positionViewAtIndex(currentIndex, ListView.Beginning);
        }
        Accessible.role: Accessible.List
        Accessible.name: title.text

        ScrollBar.vertical: ScrollBar {
            Accessible.name: title.text
        }

        // Without a place in a text the keys only scroll.
        function scroll(distance: real): void {
            contentY = Math.max(originY, Math.min(originY + Math.max(0, contentHeight - height), contentY + distance));
        }
        function pick(index: int): void {
            panel.picked(Math.max(0, Math.min(count - 1, index)));
        }
        function go(step: int): void {
            const row = itemAtIndex(panel.chosen);
            // The rest of a long note comes before the next one.
            const hidden = !row ? 0 : step > 0 ? row.y + row.height - contentY - height : contentY - row.y;
            if (panel.ofFile || hidden > 1 && row.height > height)
                scroll(step * (panel.ofFile ? Theme.gapHuge : Math.min(hidden, height / 2)));
            else
                pick(panel.chosen + step);
        }
        Keys.onUpPressed: go(-1)
        Keys.onDownPressed: go(1)
        Keys.onPressed: event => {
            const pages = event.key === Qt.Key_PageDown ? 1 : event.key === Qt.Key_PageUp ? -1 : 0;
            const ends = event.key === Qt.Key_End ? 1 : event.key === Qt.Key_Home ? -1 : 0;
            if (!pages && !ends)
                return;
            event.accepted = true;
            if (pages || panel.ofFile)
                scroll(pages ? pages * height * 0.8 : ends * contentHeight);
            else
                pick(ends > 0 ? count - 1 : 0);
        }
        Keys.onReturnPressed: if (panel.chosen >= 0)
            panel.picked(panel.chosen)

        delegate: Rectangle {
            id: row

            required property int index
            required property var modelData
            readonly property bool chosen: index === panel.chosen
            readonly property string kind: panel.ofFile ? qsTr("%1 · paragraph %2").arg(modelData.kind).arg(modelData.paragraph) : modelData.kind

            function pick(): void {
                if (panel.ofFile)
                    return;
                panel.picked(index);
                ListView.view.forceActiveFocus(Qt.MouseFocusReason);
            }

            objectName: "note_row"
            width: ListView.view.width
            height: words.implicitHeight + 14
            radius: 8
            color: chosen ? Theme.aiResult : "transparent"
            border.width: chosen && Theme.contrast ? 1 : 0
            border.color: Theme.ai
            Accessible.role: Accessible.ListItem
            Accessible.name: `${kind}. ${modelData.text}`
            Accessible.selected: chosen
            Accessible.focusable: true
            Accessible.focused: chosen && ListView.view.activeFocus
            Accessible.onPressAction: panel.picked(index)

            Rectangle {
                visible: row.chosen
                y: 8
                width: 3
                height: parent.height - 16
                radius: 2
                color: Theme.ai
            }
            Column {
                id: words
                x: 12
                y: 7
                width: parent.width - 20
                spacing: 1

                ThemedText {
                    width: parent.width
                    text: row.kind
                    color: Theme.ai
                    font.pixelSize: Theme.smallText
                    font.weight: Font.DemiBold
                    Accessible.ignored: true
                }
                // The words can be selected and copied.
                TextEdit {
                    objectName: "note_text"
                    width: parent.width
                    text: row.modelData.text
                    readOnly: true
                    selectByMouse: true
                    activeFocusOnPress: true
                    wrapMode: TextEdit.Wrap
                    textFormat: TextEdit.PlainText
                    color: Theme.ink
                    selectionColor: Theme.accent
                    selectedTextColor: Theme.accentInk
                    font.family: Theme.textFont
                    font.pixelSize: Theme.noteText
                    Accessible.ignored: true
                    onActiveFocusChanged: if (!activeFocus)
                        deselect()

                    TapHandler {
                        onTapped: row.pick()
                    }
                }
            }
            TapHandler {
                onTapped: row.pick()
            }
        }
    }
}
