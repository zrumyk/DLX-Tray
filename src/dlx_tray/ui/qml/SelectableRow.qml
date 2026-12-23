import QtQuick

// A row of a SelectableList.
Rectangle {
    id: entry

    required property int index
    required property SelectableList owner
    required property string label
    readonly property bool current: index === owner.row
    default property alias body: content.data

    width: ListView.view?.width ?? 0
    height: owner.rowHeight
    color: current ? Theme.accentSoft : pointer.hovered ? Theme.hover : "transparent"
    border.width: current ? Theme.currentFrame : 0
    border.color: Theme.ink
    Accessible.role: Accessible.ListItem
    Accessible.name: label
    Accessible.selectable: true
    Accessible.selected: current
    Accessible.focusable: true
    Accessible.focused: current && owner.focused
    Accessible.onPressAction: owner.selected(index)

    HoverHandler {
        id: pointer
    }
    TapHandler {
        onTapped: {
            entry.owner.takeFocus();
            entry.owner.selected(entry.index);
        }
        onDoubleTapped: entry.owner.opened()
    }
    Column {
        id: content
        anchors.verticalCenter: parent.verticalCenter
        x: Theme.gapLarge
        width: parent.width - 2 * Theme.gapLarge
    }
    Rectangle {
        anchors.bottom: parent.bottom
        width: parent.width
        height: 1
        color: Theme.line
    }
}
