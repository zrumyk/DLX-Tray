import QtQuick

// The waves at rest: a hem below the buttons of a sheet by AI.
AiWaves {
    id: hem

    property bool shown: true

    anchors.left: parent.left
    anchors.right: parent.right
    anchors.bottom: parent.bottom
    // The sheet is round at its corners.
    anchors.leftMargin: 12
    anchors.rightMargin: 12
    height: 13
    strength: 0.5
    opacity: shown ? 1 : 0

    Behavior on opacity {
        NumberAnimation {
            duration: hem.shown ? 2 * Theme.slow : Theme.quick
            easing.type: Easing.OutCubic
        }
    }
}
