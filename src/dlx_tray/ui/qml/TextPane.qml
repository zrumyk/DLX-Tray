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
    // The text no longer matches the other pane.
    property bool outdated: false
    property int textSize: Theme.readingText
    // The head of the sheet already leaves room above.
    property int upperMargin: Theme.gapLarge
    property int sideMargin: Theme.gapLarge
    readonly property alias length: area.length
    // What the whole text needs.
    readonly property real textHeight: area.contentHeight + area.topPadding + area.bottomPadding
    // Laying out a longer text again takes too long for every step of a window resize.
    readonly property int smoothResizeLength: 50000

    // The shell inserts long texts itself and returns whether it did.
    property var insert: (start, end, text) => false
    property var paste: (start, end) => false
    // Commits an unfinished input method text before another change.
    property var finishInput: () => {}
    // The notes of AI whose places are marked, or nothing.
    property var notes: null

    signal cursorMoved(position: int)

    // The colour behind the text, for the cover of a new part.
    property color ground: Theme.surface
    readonly property bool covered: uncover.running
    readonly property alias coveredFrom: cover.y

    // Lets a new part of the text appear. The text itself is not touched.
    function reveal(position: int): void {
        if (!Theme.animated || !visible || position >= area.length || area.length > smoothResizeLength)
            return;
        const start = area.positionToRectangle(position);
        // The words that already stand in the first line stay visible.
        cover.y = start.x > area.leftPadding + 1 ? start.y + start.height : start.y;
        // What is out of sight needs no animation, and would only cost time.
        if (cover.y < flick.contentY + flick.height)
            uncover.restart();
    }
    function showStart(): void {
        area.cursorPosition = 0;
        flick.contentY = 0;
    }
    function takeFocus(): void {
        area.forceActiveFocus();
    }
    Connections {
        target: pane.notes
        // Brings the place of a note into sight, without a cursor.
        function onPlace_requested(position: int): void {
            flick.reveal(area.positionToRectangle(position));
        }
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

        readonly property real pageStep: Math.max(height - 2 * Theme.gapLarge, Theme.gapHuge)

        // A read-only text shows no cursor, so the keys scroll it.
        function scroll(key: int, modifiers: int): bool {
            const control = modifiers & Qt.ControlModifier;
            const bottom = Math.max(0, contentHeight - height);
            let target = contentY;
            if (key === Qt.Key_Down && !control)
                target += Theme.gapHuge;
            else if (key === Qt.Key_Up && !control)
                target -= Theme.gapHuge;
            else if (key === Qt.Key_PageDown)
                target += pageStep;
            else if (key === Qt.Key_PageUp)
                target -= pageStep;
            else if (key === Qt.Key_End && control)
                target = bottom;
            else if (key === Qt.Key_Home && control)
                target = 0;
            else
                return false;
            contentY = Math.max(0, Math.min(bottom, target));
            return true;
        }
        function reveal(cursor: rect): void {
            const top = cursor.y - area.topPadding;
            const bottom = cursor.y + cursor.height + area.bottomPadding;
            if (contentY > top)
                contentY = top < area.topPadding ? 0 : top;
            else if (contentY + height < bottom)
                contentY = bottom - height;
        }

        Rectangle {
            id: cover
            z: 1
            width: flick.width
            height: Math.max(0, area.height - y)
            color: pane.ground
            opacity: 0
            visible: uncover.running

            OpacityAnimator on opacity {
                id: uncover
                running: false
                from: 1
                to: 0
                duration: Theme.medium
                easing.type: Easing.OutCubic
            }
        }
        Timer {
            id: rewrap
            interval: 150
            onTriggered: area.width = flick.width
        }
        Loader {
            active: pane.notes !== null
            anchors.fill: area
            sourceComponent: NoteMarks {
                words: area
                view: flick
                notes: pane.notes
            }
        }
        TextEdit {
            id: area
            objectName: pane.editorName
            height: Math.max(flick.height, contentHeight + topPadding + bottomPadding)
            leftPadding: pane.sideMargin
            rightPadding: pane.sideMargin
            topPadding: pane.upperMargin
            bottomPadding: Theme.gapLarge
            readonly property bool blocked: pane.readOnly || pane.locked
            // TextEdit moves the cursor to the end when it becomes editable again.
            onBlockedChanged: {
                const position = cursorPosition;
                const [start, end] = [selectionStart, selectionEnd];
                readOnly = blocked;
                if (start === end)
                    cursorPosition = position;
                else if (position === start)
                    select(end, start);
                else
                    select(start, end);
            }
            Component.onCompleted: readOnly = blocked
            onCursorPositionChanged: if (activeFocus) pane.cursorMoved(selectionStart)
            wrapMode: TextEdit.Wrap
            textFormat: TextEdit.PlainText
            selectByMouse: true
            persistentSelection: true
            activeFocusOnTab: true
            color: pane.outdated ? Theme.muted : Theme.ink
            selectionColor: Theme.accent
            selectedTextColor: Theme.accentInk
            cursorDelegate: Caret {
                name: pane.editorName + "_caret"
                shown: area.cursorVisible
                textFont: area.font
            }
            font.family: Theme.textFont
            font.pixelSize: pane.textSize
            Accessible.role: Accessible.EditableText
            Accessible.name: pane.label
            Accessible.multiLine: true
            Accessible.readOnly: readOnly
            // The result keeps its place while a translation adds text to it.
            onCursorRectangleChanged: if (activeFocus && (!pane.readOnly || press.active)) flick.reveal(cursorRectangle)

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
                } else if (readOnly ? flick.scroll(event.key, event.modifiers) : movePage(event.key, event.modifiers)) {
                    event.accepted = true;
                }
            }

            function movePage(key: int, modifiers: int): bool {
                if ((key !== Qt.Key_PageDown && key !== Qt.Key_PageUp) || modifiers & ~(Qt.ShiftModifier | Qt.KeypadModifier))
                    return false;
                const step = key === Qt.Key_PageDown ? flick.pageStep : -flick.pageStep;
                const target = positionAt(cursorRectangle.x, cursorRectangle.y + cursorRectangle.height / 2 + step);
                if (modifiers & Qt.ShiftModifier)
                    moveCursorSelection(target);
                else
                    cursorPosition = target;
                return true;
            }
            function pasteText(): void {
                pane.finishInput();
                if (!readOnly && !pane.paste(selectionStart, selectionEnd))
                    paste();
            }

            PointHandler {
                id: press
                acceptedButtons: Qt.LeftButton
                // The first click also brings the focus, and the cursor has moved before that.
                onActiveChanged: if (!active)
                    pane.cursorMoved(area.selectionStart)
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
        objectName: pane.editorName + "_hint"
        visible: area.length === 0 && !area.preeditText
        // Beside the cursor, about where the first letter will stand.
        x: pane.sideMargin + 2
        y: pane.upperMargin
        text: pane.placeholder
        color: Theme.muted
        font.pixelSize: pane.textSize
        Accessible.ignored: true
    }
    DropArea {
        anchors.fill: parent
        enabled: !area.readOnly
        keys: ["text/plain"]
        // Files belong to the window.
        onEntered: drag => drag.accepted = drag.hasText && !drag.urls.some(url => url.toString().startsWith("file:"))
        onPositionChanged: drag => {
            const place = area.positionToRectangle(positionAt(drag.x, drag.y));
            dropMark.x = place.x;
            dropMark.y = place.y - flick.contentY;
            dropMark.height = place.height;
        }
        onDropped: drop => {
            pane.finishInput();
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

        // Shows where the text will go. Moving the real cursor would clear the selection.
        Rectangle {
            id: dropMark
            visible: parent.containsDrag
            width: 2
            color: Theme.accent
        }
    }
    Rectangle {
        objectName: pane.editorName + "_focus"
        visible: area.readOnly && area.activeFocus && Theme.showsFocus
        anchors.fill: parent
        anchors.margins: 2
        radius: Theme.radius
        color: "transparent"
        border.width: Theme.focusWidth
        border.color: Theme.ink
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
