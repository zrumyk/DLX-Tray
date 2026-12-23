pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// A plain text editor. The shell gives it a document, so nothing here may assign `text`.
Item {
    id: pane

    required property string label
    required property string placeholder
    required property string editorName
    property bool readOnly: false
    // While a long text is being inserted nobody else may edit the document.
    property bool locked: false
    readonly property alias length: area.length
    // Laying out a longer text again takes too long for every step of a window resize.
    readonly property int smoothResizeLength: 50000

    // The shell inserts long texts itself and returns whether it did.
    property var insert: (start, end, text) => false
    property var paste: (start, end) => false

    function showStart(): void {
        area.cursorPosition = 0;
        flick.contentY = 0;
    }
    function takeFocus(): void {
        area.forceActiveFocus();
    }

    Flickable {
        id: flick
        anchors.fill: parent
        clip: true
        contentWidth: width
        contentHeight: area.height
        boundsBehavior: Flickable.StopAtBounds
        onWidthChanged: area.length > pane.smoothResizeLength ? rewrap.restart() : area.width = width

        ScrollBar.vertical: ScrollBar {
            Accessible.name: pane.label
        }

        function reveal(cursor: rect): void {
            const top = cursor.y - area.topPadding;
            const bottom = cursor.y + cursor.height + area.bottomPadding;
            if (contentY > top)
                contentY = Math.max(0, top);
            else if (contentY + height < bottom)
                contentY = bottom - height;
        }

        Timer {
            id: rewrap
            interval: 150
            onTriggered: area.width = flick.width
        }
        TextEdit {
            id: area
            objectName: pane.editorName
            height: Math.max(flick.height, contentHeight + topPadding + bottomPadding)
            leftPadding: Theme.gapLarge
            rightPadding: Theme.gapLarge
            topPadding: Theme.gapLarge
            bottomPadding: Theme.gapLarge
            readonly property bool blocked: pane.readOnly || pane.locked
            // TextEdit moves the cursor to the end when it becomes editable again.
            onBlockedChanged: {
                const position = cursorPosition;
                readOnly = blocked;
                cursorPosition = position;
            }
            Component.onCompleted: readOnly = blocked
            wrapMode: TextEdit.Wrap
            textFormat: TextEdit.PlainText
            selectByMouse: true
            persistentSelection: true
            activeFocusOnTab: true
            color: Theme.ink
            selectionColor: Theme.accent
            selectedTextColor: Theme.accentInk
            font.family: Theme.textFont
            font.pixelSize: Theme.readingText
            Accessible.role: Accessible.EditableText
            Accessible.name: pane.label
            Accessible.multiLine: true
            Accessible.readOnly: readOnly
            // The result keeps its place while a translation adds text to it.
            onCursorRectangleChanged: if (activeFocus) flick.reveal(cursorRectangle)

            Keys.priority: Keys.BeforeItem
            Keys.onTabPressed: nextItemInFocusChain().forceActiveFocus(Qt.TabFocusReason)
            Keys.onBacktabPressed: nextItemInFocusChain(false).forceActiveFocus(Qt.BacktabFocusReason)
            Keys.onPressed: event => {
                if (event.matches(StandardKey.Paste)) {
                    pasteText();
                    event.accepted = true;
                } else if (event.key === Qt.Key_Menu) {
                    menu.popup(area, cursorRectangle.x, cursorRectangle.y + cursorRectangle.height);
                    event.accepted = true;
                }
            }

            function pasteText(): void {
                if (!readOnly && !pane.paste(selectionStart, selectionEnd))
                    paste();
            }

            TapHandler {
                acceptedButtons: Qt.RightButton
                onTapped: point => {
                    area.forceActiveFocus();
                    menu.popup(area, point.position.x, point.position.y);
                }
            }
        }
    }
    ThemedText {
        visible: area.length === 0 && !area.preeditText
        x: Theme.gapLarge
        y: Theme.gapLarge
        text: pane.placeholder
        color: Theme.muted
        font.pixelSize: Theme.readingText
        Accessible.ignored: true
    }
    DropArea {
        anchors.fill: parent
        enabled: !area.readOnly
        keys: ["text/plain"]
        // Files belong to the window.
        onEntered: drag => drag.accepted = drag.hasText && !drag.hasUrls
        onPositionChanged: drag => area.cursorPosition = positionAt(drag.x, drag.y)
        onDropped: drop => {
            const position = positionAt(drop.x, drop.y);
            area.forceActiveFocus();
            area.cursorPosition = position;
            if (!pane.insert(position, position, drop.text))
                area.insert(position, drop.text);
            drop.accept(Qt.CopyAction);
        }

        function positionAt(x: real, y: real): int {
            return area.positionAt(x, y + flick.contentY);
        }
    }
    ThemedMenu {
        id: menu

        ThemedMenuItem {
            objectName: "undo"
            text: qsTr("Undo")
            available: !pane.readOnly
            enabled: area.canUndo && !pane.locked
            onTriggered: area.undo()
        }
        ThemedMenuItem {
            objectName: "redo"
            text: qsTr("Redo")
            available: !pane.readOnly
            enabled: area.canRedo && !pane.locked
            onTriggered: area.redo()
        }
        ThemedMenuItem {
            objectName: "cut"
            text: qsTr("Cut")
            available: !pane.readOnly
            enabled: area.selectedText && !pane.locked
            onTriggered: area.cut()
        }
        ThemedMenuItem {
            objectName: "copy"
            text: qsTr("Copy")
            enabled: area.selectedText
            onTriggered: area.copy()
        }
        ThemedMenuItem {
            objectName: "paste"
            text: qsTr("Paste")
            available: !pane.readOnly
            enabled: area.canPaste && !pane.locked
            onTriggered: area.pasteText()
        }
        ThemedMenuItem {
            objectName: "delete"
            text: qsTr("Delete")
            available: !pane.readOnly
            enabled: area.selectedText && !pane.locked
            onTriggered: area.remove(area.selectionStart, area.selectionEnd)
        }
        ThemedMenuItem {
            objectName: "select_all"
            text: qsTr("Select all")
            enabled: area.length > 0
            onTriggered: area.selectAll()
        }
    }
}
