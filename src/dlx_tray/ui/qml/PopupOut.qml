import QtQuick

// How panels and lists close.
Transition {
    NumberAnimation {
        property: "opacity"
        to: Theme.animated ? 0 : 1
        duration: Theme.animated ? 100 : 0
    }
}
