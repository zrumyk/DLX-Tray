import QtQuick
import QtQuick.Controls.Basic

// Minimize, maximize or close. Windows reports the pointer over it, because it handles these places itself.
AbstractButton {
    id: button

    required property string glyph
    required property string hint
    property bool pointed: false
    property bool closes: false
    readonly property bool lit: pointed || hovered

    implicitWidth: Theme.windowButtonWidth
    implicitHeight: Theme.barHeight
    // As in every window of Windows, the keys are Alt+Space and Alt+F4.
    focusPolicy: Qt.NoFocus
    Accessible.role: Accessible.Button
    Accessible.name: hint

    contentItem: Icon {
        text: button.glyph
        size: 10
        color: button.lit && button.closes ? Theme.closeInk : Theme.barText(button.Window.active, true)
    }
    background: Rectangle {
        color: !button.lit ? "transparent" : button.closes ? Theme.closeHover : Theme.barHover
        // A contrast theme has no colour for this.
        border.width: button.lit && Theme.contrast ? 1 : 0
        border.color: Theme.barInk
    }
}
