import QtQuick
import QtQuick.Controls.Basic

// One line of text. A tooltip shows it in full when it does not fit.
ThemedText {
    id: line

    property string hint
    property bool showsHint: true

    elide: Text.ElideRight
    ToolTip.visible: showsHint && hover.hovered && (truncated || hint)
    ToolTip.delay: 600
    ToolTip.text: hint || text

    HoverHandler {
        id: hover
    }
}
