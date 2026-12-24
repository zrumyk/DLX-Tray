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
    radius: Theme.radius
    color: current ? Theme.surface : pointer.hovered ? Theme.hover : "transparent"
    border.width: current ? Math.max(1, Theme.currentFrame) : 0
    border.color: Theme.contrast ? Theme.ink : Theme.line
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
        visible: entry.current
        anchors.verticalCenter: parent.verticalCenter
        width: 3
        height: Math.round(parent.height / 2)
        radius: 2
        color: Theme.accent
    }
}
