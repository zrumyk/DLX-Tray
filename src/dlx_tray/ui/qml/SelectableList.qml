pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// A framed list with one selected row. The owner decides which row that is.
Rectangle {
    id: frame

    required property string label
    property int row: -1
    property int rowHeight: 80
    property alias model: view.model
    property alias delegate: view.delegate

    signal selected(int row)
    signal opened
    signal deletePressed

    function takeFocus(): void {
        clicked = true;
        view.forceActiveFocus();
    }
    function showRow(): void {
        if (row >= 0)
            view.positionViewAtIndex(row, ListView.Contain);
    }

    readonly property bool focused: view.activeFocus
    // A click marks the row, so the frame is only for the keyboard.
    property bool clicked: false
    readonly property bool framed: focused && !clicked

    radius: Theme.panelRadius
    color: Theme.surface
    border.width: framed ? Theme.focusWidth : 1
    border.color: framed ? Theme.ink : Theme.line
    onRowChanged: Qt.callLater(showRow)

    ListView {
        id: view
        objectName: frame.objectName + "_view"
        anchors.fill: parent
        anchors.margins: Theme.focusWidth
        clip: true
        activeFocusOnTab: true
        onFocusChanged: if (!focus) frame.clicked = false
        keyNavigationEnabled: false
        currentIndex: -1
        boundsBehavior: Flickable.StopAtBounds
        // A new model starts at the top.
        onCountChanged: Qt.callLater(frame.showRow)
        Accessible.role: Accessible.List
        Accessible.name: frame.label
        ScrollBar.vertical: ScrollBar {
            Accessible.name: frame.label
        }

        readonly property int pageRows: Math.max(1, Math.floor(height / frame.rowHeight) - 1)

        Keys.onPressed: event => {
            const last = count - 1;
            const targets = {
                [Qt.Key_Up]: frame.row - 1,
                [Qt.Key_Down]: frame.row + 1,
                [Qt.Key_PageUp]: frame.row - pageRows,
                [Qt.Key_PageDown]: frame.row + pageRows,
                [Qt.Key_Home]: 0,
                [Qt.Key_End]: last
            };
            if (event.key in targets)
                frame.selected(Math.max(0, Math.min(last, targets[event.key])));
            else if (event.key === Qt.Key_Delete && !event.isAutoRepeat)
                frame.deletePressed();
            else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && !event.isAutoRepeat)
                frame.opened();
            else
                return;
            event.accepted = true;
        }
    }
}
