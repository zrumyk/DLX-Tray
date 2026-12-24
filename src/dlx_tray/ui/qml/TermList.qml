pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// Glossary terms, with a field in every cell while they are edited.
Rectangle {
    id: table

    required property var model
    property bool editable: false
    // Extracted terms also show where they come from.
    property bool candidates: false
    property string prefix
    // The controls before and after an edited table.
    property Item previous
    property Item next
    readonly property int count: model?.count ?? 0
    readonly property int lastColumn: Math.min(shares.length, 5) - 1
    // A narrow table shows only the terms and their equivalents, unless they are edited.
    readonly property var shares: candidates ? [0.18, 0.18, 0.15, 0.17, 0.11, 0.1, 0.11] : editable ? [0.23, 0.22, 0.21, 0.2, 0.14] : width > 480 ? [0.34, 0.34, 0.32] : [0.5, 0.5]
    // Which values stand in the columns. The priority and the part of speech are seen in the editor.
    readonly property var fields: candidates || editable ? [0, 1, 2, 3, 4, 5, 6] : [0, 1, 3]
    readonly property var titles: [qsTr("Source term"), qsTr("Equivalent"), qsTr("Part of speech"), qsTr("Notes"), qsTr("Priority"), qsTr("Category"), qsTr("Occurrences")]
    readonly property int checkWidth: editable ? 36 : 0
    readonly property int rowHeight: editable ? 46 : 38

    function cellWidth(column: int): real {
        return Math.floor((width - 2 * Theme.gapMedium - checkWidth) * shares[column]);
    }
    function add(): void {
        model.add();
        focusCell(count - 1, 0);
    }
    // Only rows near the view exist, so the usual Tab order would skip the others.
    // Column -1 is the check box.
    function focusCell(row: int, column: int): void {
        if (row < 0) {
            previous.forceActiveFocus(Qt.BacktabFocusReason);
        } else if (row >= count) {
            next.forceActiveFocus(Qt.TabFocusReason);
        } else {
            list.forceLayout();
            list.positionViewAtIndex(row, ListView.Contain);
            (list.itemAtIndex(row) as TermRow)?.focusColumn(column);
        }
    }
    function move(event: var, row: int, column: int): void {
        if (event.key === Qt.Key_Up && row > 0)
            focusCell(row - 1, column);
        else if (event.key === Qt.Key_Down && row < count - 1)
            focusCell(row + 1, column);
        else if (event.key === Qt.Key_Tab)
            column < lastColumn ? focusCell(row, column + 1) : focusCell(row + 1, -1);
        else if (event.key === Qt.Key_Backtab)
            column >= 0 ? focusCell(row, column - 1) : focusCell(row - 1, lastColumn);
        else
            return;
        event.accepted = true;
    }

    color: "transparent"
    border.color: Theme.line
    radius: Theme.radius

    Rectangle {
        id: header
        x: 1
        y: 1
        width: parent.width - 2
        height: table.rowHeight
        color: Theme.sunken
        topLeftRadius: Theme.radius
        topRightRadius: Theme.radius

        Row {
            x: Theme.gapMedium + table.checkWidth

            Repeater {
                model: table.shares.length

                ElidedText {
                    required property int index

                    width: table.cellWidth(index)
                    height: table.rowHeight
                    rightPadding: Theme.gap
                    text: table.titles[table.fields[index]]
                    color: Theme.muted
                    font.pixelSize: Theme.noteText
                }
            }
        }
    }
    ListView {
        id: list
        objectName: table.prefix + "terms"
        anchors.fill: parent
        anchors.topMargin: table.rowHeight
        anchors.margins: 1
        clip: true
        activeFocusOnTab: !table.editable
        keyNavigationEnabled: false
        currentIndex: -1
        boundsBehavior: Flickable.StopAtBounds
        model: table.model
        Accessible.role: Accessible.List
        Accessible.name: qsTr("Glossary terms")
        Keys.onPressed: event => {
            const page = Math.max(table.rowHeight, height - table.rowHeight);
            const targets = {
                [Qt.Key_Up]: contentY - table.rowHeight,
                [Qt.Key_Down]: contentY + table.rowHeight,
                [Qt.Key_PageUp]: contentY - page,
                [Qt.Key_PageDown]: contentY + page,
                [Qt.Key_Home]: 0,
                [Qt.Key_End]: contentHeight
            };
            if (table.editable || !(event.key in targets))
                return;
            contentY = Math.max(0, Math.min(contentHeight - height, targets[event.key]));
            event.accepted = true;
        }
        ScrollBar.vertical: ScrollBar {
            Accessible.name: qsTr("Glossary terms")
        }

        delegate: TermRow {}
    }

    component TermRow: Item {
        id: term

        required property int index
        required property string source_term
        required property string target_term
        required property string pos
        required property string notes
        required property string priority
        required property bool chosen
        required property string category
        required property string occurrences
        readonly property var values: [source_term, target_term, pos, notes, priority, category, occurrences]

        function focusColumn(column: int): void {
            if (column < 0)
                check.forceActiveFocus(Qt.TabFocusReason);
            else
                (cells.itemAt(column) as TermCell).edit();
        }

        width: ListView.view?.width ?? 0
        height: table.rowHeight
        Accessible.role: Accessible.ListItem
        Accessible.name: values.filter(value => value).join(", ")

        ThemedCheck {
            id: check
            x: Theme.gapMedium
            visible: table.editable
            height: parent.height
            width: table.checkWidth
            text: ""
            checked: term.chosen
            Accessible.name: qsTr("Select %1").arg(term.source_term)
            onToggled: table.model.choose(term.index, checked)
            Keys.onPressed: event => table.move(event, term.index, -1)
        }
        Row {
            x: Theme.gapMedium + table.checkWidth

            Repeater {
                id: cells
                model: table.shares.length

                TermCell {
                    required property int index

                    width: table.cellWidth(index)
                    height: table.rowHeight
                    editable: table.editable && index <= table.lastColumn
                    label: table.titles[table.fields[index]]
                    value: term.values[table.fields[index]]
                    onEdited: text => table.model.edit(term.index, index, text)
                    onKeyPressed: event => table.move(event, term.index, index)
                }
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
