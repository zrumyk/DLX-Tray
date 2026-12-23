import QtQuick
import QtQuick.Controls.Basic

// One line of text. A tooltip shows it in full when it does not fit.
ThemedText {
    id: line

    property string hint

    elide: Text.ElideRight
    ToolTip.visible: hover.hovered && (truncated || hint)
    ToolTip.delay: 600
    ToolTip.text: hint || text

    HoverHandler {
        id: hover
    }
}
