import QtQuick
import QtQuick.Controls.Basic

Button {
    id: button

    property string glyph
    // Shows that the button opens a list.
    property bool opensList: false
    property bool primary: false
    // Asks AI, or belongs to its translation.
    property bool ai: false
    // Only opens AI, and sends nothing.
    property bool leadsToAi: false
    property bool quiet: false
    // On a coloured sheet a button without a border brings its own ground.
    property bool raised: false
    property bool dangerous: false
    // One of several quiet buttons can stand for what is shown.
    property bool current: false
    property string hint
    // A window that is cut to its content has no room for a tooltip.
    property bool showsHint: true
    property color glyphColor: textColor
    readonly property color textColor: primary ? (ai ? Theme.aiInk : Theme.accentInk) : dangerous ? Theme.danger : leadsToAi ? Theme.ai : Theme.ink

    implicitHeight: Theme.controlHeight
    horizontalPadding: text ? 14 : 12
    verticalPadding: 0
    opacity: enabled ? 1 : Theme.disabledOpacity
    Accessible.name: text || hint
    Accessible.description: text ? hint : ""
    Keys.onReturnPressed: event => press(event)
    Keys.onEnterPressed: event => press(event)

    function press(event: var): void {
        // Ctrl+Enter translates, so it must not press the focused button.
        if (event.modifiers & ~Qt.KeypadModifier)
            event.accepted = false;
        else if (!event.isAutoRepeat)
            click();
    }

    ToolTip.visible: hint && showsHint && (hovered || visualFocus)
    ToolTip.delay: 600
    ToolTip.text: hint

    contentItem: Row {
        spacing: Theme.gap

        Icon {
            visible: button.glyph
            text: button.glyph
            color: button.glyphColor
            height: parent.height
        }
        ThemedText {
            visible: button.text
            text: button.text
            color: button.textColor
            font.weight: button.primary || button.current ? Font.DemiBold : Font.Normal
            height: parent.height
            Accessible.ignored: true
        }
        Icon {
            visible: button.opensList
            size: 10
            text: "\uE70D"
            color: button.textColor
            height: parent.height
        }
    }
    background: Rectangle {
        radius: Theme.radius
        color: button.primary ? (button.ai ? Theme.ai : Theme.accent) : button.hovered || button.down || button.current ? Theme.hover : button.quiet && !button.raised ? "transparent" : Theme.surface
        border.width: button.primary || ((button.quiet || button.raised) && !Theme.contrast) ? 0 : 1
        border.color: Theme.control

        Rectangle {
            visible: button.activeFocus && Theme.showsFocus
            anchors.fill: parent
            anchors.margins: -3
            radius: Theme.radius + 3
            color: "transparent"
            border.width: Theme.focusWidth
            border.color: Theme.ink
        }
    }
}
