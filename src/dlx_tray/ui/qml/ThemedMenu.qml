import QtQuick
import QtQuick.Controls.Basic

Menu {
    id: menu

    padding: Theme.gapSmall
    transformOrigin: Menu.TopLeft
    enter: PopupIn {}
    exit: PopupOut {}
    background: Rectangle {
        implicitWidth: 200
        radius: Theme.radius
        color: Theme.surface
        border.color: Theme.control
    }
}
