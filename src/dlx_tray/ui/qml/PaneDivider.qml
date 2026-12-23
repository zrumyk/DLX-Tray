import QtQuick

// The border between two panes. Dragging it reports how far it should move.
MouseArea {
    property real grabbedAt

    signal moved(distance: real)

    cursorShape: Qt.SplitHCursor
    preventStealing: true
    onPressed: mouse => grabbedAt = mouse.x
    onPositionChanged: mouse => moved(mouse.x - grabbedAt)
}
