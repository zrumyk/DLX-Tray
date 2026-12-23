import QtQuick
import QtQuick.Controls.Basic

// Shows a hint over a disabled control, which gets no hover events itself.
Item {
    id: area

    default property Item control
    property string hint

    implicitWidth: control ? control.implicitWidth : 0
    implicitHeight: control ? control.implicitHeight : 0
    children: control ? [control] : []

    ToolTip.visible: hint && control && !control.enabled && hover.hovered
    ToolTip.delay: 600
    ToolTip.text: hint

    HoverHandler {
        id: hover
    }
}
