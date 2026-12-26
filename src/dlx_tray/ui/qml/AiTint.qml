import QtQuick

// The colour of a sheet by AI. Only the switch fades it in, so a new theme changes all colours at once.
Rectangle {
    id: tint

    required property bool shown
    readonly property Rectangle ground: parent as Rectangle

    anchors.fill: parent
    anchors.margins: ground.border.width
    radius: ground.radius
    color: Theme.aiResult
    opacity: shown ? 1 : 0
    visible: opacity > 0

    Behavior on opacity {
        NumberAnimation {
            duration: Theme.medium
        }
    }
}
